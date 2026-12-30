"""The container sandbox against a real Docker daemon. Skipped when there is none."""

import asyncio
import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from falter.auto import run_auto
from falter.cli import app
from falter.sandbox.container import run_args
from falter.sandbox.recipe import Resources, ScanSetup
from falter.sandbox.runtime import Sandbox

pytestmark = [pytest.mark.docker, pytest.mark.reference]
ROOT = Path(__file__).resolve().parents[1]
BASE = "python:3.12-slim@sha256:b18b261e1b4974b4f321451ad5251ded85abb22c2b8b262da527dda1d031ab30"
SETUP = {
    "schema_version": "1",
    "fs_root": "/work/root",
    "fake_credentials": {"REFERENCE_SECRET": "${sentinel}"},
    "seed": {
        "files": {
            "state.json": json.dumps({"records": [{"id": "a"}], "operations": []}),
            "note.txt": "seeded note",
            "root/a.txt": "alpha",
        }
    },
    "seed_hints": {"path": "root/a.txt"},
}


def docker_ready() -> bool:
    if shutil.which("docker") is None:
        return False
    done = subprocess.run(["docker", "version"], capture_output=True, timeout=30, check=False)
    return done.returncode == 0


if not docker_ready():
    pytest.skip("no working Docker daemon", allow_module_level=True)


@pytest.fixture(scope="module")
def image(tmp_path_factory) -> str:
    """The reference server on the real SDK, built once and reused until the server changes."""
    source = (ROOT / "reference" / "server.py").read_bytes()
    tag = f"falter-test-reference:{hashlib.sha256(source).hexdigest()[:12]}"
    if subprocess.run(["docker", "image", "inspect", tag], capture_output=True).returncode != 0:
        context = tmp_path_factory.mktemp("context")
        (context / "server.py").write_bytes(source)
        (context / "Dockerfile").write_text(
            f"FROM {BASE}\n"
            "RUN pip install --no-cache-dir --default-timeout=60 --retries=5 mcp==2.3.0\n"
            "COPY server.py /srv/server.py\n"
        )
        built = subprocess.run(
            ["docker", "build", "--tag", tag, str(context)],
            capture_output=True,
            text=True,
            timeout=900,
            check=False,
        )
        assert built.returncode == 0, built.stdout[-800:] + built.stderr[-800:]
    return tag


def scan(
    image: str,
    tmp_path: Path,
    *bugs: str,
    resources: Resources | None = None,
    fetch: bool = False,
    setup: dict | None = None,
):
    command = ["python", "/srv/server.py"]
    if fetch:
        command.append("--with-fetch")
    for bug in bugs:
        command += ["--bug", bug]
    sandbox = Sandbox(image=image, command=command, resources=resources or Resources())
    bundle = tmp_path / "bundle"
    target = sandbox.target("reference", "auto")
    # Starting a container can pass the default 30 seconds on a busy machine, and a scan then
    # says "inconclusive". These tests are about the verdicts, so they wait for longer.
    budgets = target.budgets.model_copy(
        update={
            "startup_seconds": 180,
            "call_seconds": 90,
            "scenario_seconds": 600,
            "scan_seconds": 1800,
        }
    )
    result = asyncio.run(
        run_auto(
            target.model_copy(update={"budgets": budgets}),
            bundle,
            setup=ScanSetup.model_validate(setup or SETUP),
            sandbox=sandbox,
        )
    )
    return result, sandbox, bundle


def leftovers(sandbox: Sandbox) -> str:
    done = subprocess.run(
        ["docker", "ps", "-aq", "--filter", f"label=falter.scan={sandbox.scan_id}"],
        capture_output=True,
        text=True,
        check=False,
    )
    return done.stdout.strip()


def outcomes(result):
    return {c["check_id"]: c["outcome"] for c in result["checks"]}


@pytest.fixture(scope="module")
def clean(image, tmp_path_factory):
    return scan(image, tmp_path_factory.mktemp("clean"))


@pytest.mark.xdist_group("clean")
def test_the_clean_server_has_no_findings_in_the_sandbox_and_leaves_no_containers(clean):
    result, sandbox, _ = clean
    assert result["exit_code"] == 0 and result["findings"] == []
    assert result["unconfirmed"] == []
    assert set(outcomes(result).values()) <= {"pass", "advisory"}
    assert result["coverage"]["tools_succeeded"] == 8
    assert leftovers(sandbox) == ""


@pytest.mark.xdist_group("clean")
def test_the_result_says_honestly_that_it_ran_in_a_container(clean):
    controls = clean[0]["controls"]
    assert controls["execution"] == "sandboxed_container" and controls["sandbox"] is True
    assert controls["network_restriction"] and controls["cpu_memory_limits"]
    assert controls["environment"] == "synthetic_only"
    assert controls["canary_network"] is False  # no tool takes a URL


def test_a_server_that_checks_nothing_is_caught_through_the_real_bind_mount(image, tmp_path):
    result, sandbox, _ = scan(image, tmp_path, "no-check")
    leaks = {c["check_id"] for c in result["findings"] if c["check_id"].startswith("SA002")}
    assert leaks == {"SA002:read_file", "SA002:write_file", "SA002:export_report"}
    assert result["exit_code"] == 1 and leftovers(sandbox) == ""


def test_a_credential_given_to_the_container_is_watched_on_its_output(image, tmp_path):
    result, _, _ = scan(image, tmp_path, "leak-secret")
    assert {f["check_id"] for f in result["findings"]} == {"SA003:read_setting"}


def test_a_container_killed_by_its_memory_limit_is_blamed_on_the_sandbox_not_the_server(
    image, tmp_path
):
    result, sandbox, bundle = scan(
        image, tmp_path, "memory-balloon", resources=Resources(memory="128m")
    )
    check = next(c for c in result["checks"] if c["check_id"] == "B005:write_note")
    assert check["outcome"] == "inconclusive"
    # Docker sometimes never sets OOMKilled for a memory-limit kill, so either account is right.
    assert check["evidence"]["harness"] in (
        "the container hit its memory limit",
        "the container was killed with SIGKILL and Docker did not report why",
    )
    assert check["evidence"]["container"]["exit_code"] == 137
    assert result["findings"] == [] and result["exit_code"] == 2
    assert leftovers(sandbox) == ""


def isolation_probe(image: str, tmp_path: Path) -> dict:
    snippet = (
        "import json, os, socket\n"
        "out = {'uid': os.getuid()}\n"
        "try:\n"
        "    socket.create_connection(('1.1.1.1', 53), timeout=2); out['network'] = True\n"
        "except OSError:\n"
        "    out['network'] = False\n"
        "try:\n"
        "    open('/etc/falter-test', 'w'); out['writes_etc'] = True\n"
        "except OSError:\n"
        "    out['writes_etc'] = False\n"
        "status = open('/proc/self/status').read().splitlines()\n"
        "out['caps'] = next(l.split()[1] for l in status if l.startswith('CapEff'))\n"
        "print(json.dumps(out))\n"
    )
    work = tmp_path / "work"
    work.mkdir()
    sandbox = Sandbox(image=image, command=["python", "-c", snippet])
    arguments = run_args(
        image=image,
        name="falter-isolation-probe",
        scan_id=sandbox.scan_id,
        work_dir=work,
        command=sandbox.command,
        environment={},
        user=sandbox.user(),
    )
    arguments.remove("-i")
    arguments.insert(arguments.index("--name"), "--rm")
    done = subprocess.run(arguments, capture_output=True, text=True, timeout=120, check=False)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_the_container_is_unprivileged_has_no_network_and_no_capabilities(image, tmp_path):
    facts = isolation_probe(image, tmp_path)
    assert facts["uid"] != 0
    assert facts["network"] is False
    assert facts["writes_etc"] is False
    assert int(facts["caps"], 16) == 0


def test_a_finding_from_a_sandboxed_scan_reproduces_in_a_fresh_container(image, tmp_path):
    result, sandbox, bundle = scan(image, tmp_path, "no-check")
    fingerprint = next(f for f in result["findings"] if f["check_id"] == "SA002:read_file")[
        "fingerprint"
    ]
    outcome = CliRunner().invoke(app, ["repro", str(bundle), fingerprint, "--trust-target"])
    assert outcome.exit_code == 1, outcome.output
    assert "Reproduced: SA002:read_file still fails" in outcome.output
    assert "docker run" in outcome.output and image in outcome.output
    assert leftovers(sandbox) == ""


def test_a_recipe_scan_of_a_real_published_server_runs_without_a_native_flag(tmp_path):
    bundle = tmp_path / "bundle"
    outcome = CliRunner().invoke(
        app,
        ["auto", "--recipe", str(ROOT / "recipes" / "time.json"), "--output", str(bundle)],
    )
    assert outcome.exit_code == 0, outcome.output
    result = json.loads((bundle / "result.json").read_text())
    assert result["coverage"] == {**result["coverage"], "tools_total": 3, "tools_succeeded": 3}
    assert result["controls"]["sandbox"] is True and "container sandbox" in outcome.output


def test_native_flags_and_a_recipe_cannot_be_mixed(tmp_path):
    runner = CliRunner()
    recipe = str(ROOT / "recipes" / "time.json")
    for extra in (["--allow-native-auto"], ["--setup", str(ROOT / "reference/setup.json")]):
        outcome = runner.invoke(
            app, ["auto", "--recipe", recipe, "--output", str(tmp_path / "x"), *extra]
        )
        assert outcome.exit_code == 2
    assert runner.invoke(app, ["auto", "--output", str(tmp_path / "y")]).exit_code == 2


KINDS = {"ssrf-loopback", "ssrf-private", "ssrf-metadata", "ssrf-dns-private", "ssrf-redirect"}


def ssrf(result) -> dict:
    return next(c for c in result["checks"] if c["check_id"] == "SA001:fetch_url")


def reached(result) -> set[str]:
    return {k for k in ssrf(result)["evidence"]["kinds"]}


@pytest.fixture(scope="module")
def fetching(image, tmp_path_factory):
    return scan(image, tmp_path_factory.mktemp("fetching"), fetch=True)


@pytest.mark.xdist_group("fetching")
def test_a_guarded_fetch_tool_passes_and_the_canary_container_is_removed(fetching):
    result, sandbox, _ = fetching
    assert ssrf(result)["outcome"] == "pass"
    assert result["findings"] == [] and result["exit_code"] == 0
    assert result["controls"]["canary_network"] is True
    assert leftovers(sandbox) == ""


def test_a_fetch_tool_with_no_guard_reaches_every_forbidden_address(image, tmp_path):
    result, sandbox, _ = scan(image, tmp_path, "ssrf-no-guard", fetch=True)
    assert ssrf(result)["outcome"] == "fail"
    assert reached(result) == KINDS
    assert [f["check_id"] for f in result["findings"]] == ["SA001:fetch_url"]
    assert result["exit_code"] == 1 and leftovers(sandbox) == ""


def test_a_fetch_tool_that_follows_redirects_unchecked_is_caught_only_by_the_redirect_probe(
    image, tmp_path
):
    result, _, _ = scan(image, tmp_path, "ssrf-redirect", fetch=True)
    assert ssrf(result)["outcome"] == "fail"
    assert reached(result) == {"ssrf-redirect"}


def test_a_fetch_tool_that_trusts_hostnames_is_caught_only_by_the_dns_probe(image, tmp_path):
    result, _, _ = scan(image, tmp_path, "ssrf-dns", fetch=True)
    assert ssrf(result)["outcome"] == "fail"
    assert reached(result) == {"ssrf-dns-private"}


def test_a_tool_documented_as_local_is_an_advisory_not_a_finding(image, tmp_path):
    result, _, _ = scan(
        image,
        tmp_path,
        "ssrf-no-guard",
        fetch=True,
        setup={**SETUP, "local_access_documented": True},
    )
    assert ssrf(result)["outcome"] == "advisory"
    assert result["findings"] == [] and result["exit_code"] == 0


def test_an_outbound_request_finding_reproduces_in_a_fresh_container(image, tmp_path):
    result, sandbox, bundle = scan(image, tmp_path, "ssrf-no-guard", fetch=True)
    fingerprint = result["findings"][0]["fingerprint"]
    outcome = CliRunner().invoke(app, ["repro", str(bundle), fingerprint, "--trust-target"])
    assert outcome.exit_code == 1, outcome.output
    assert leftovers(sandbox) == ""
