import json
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from falter.artifacts import digest
from falter.cli import app
from falter.repro import find_finding

# One worker, so the module's shared scan runs once under `--dist loadgroup`.
pytestmark = [pytest.mark.reference, pytest.mark.xdist_group("repro")]
ROOT = Path(__file__).resolve().parents[1]
SETUP = {
    "schema_version": "1",
    "fs_root": "/work/root",
    "seed": {
        "files": {
            "state.json": json.dumps({"records": [], "operations": []}),
            "note.txt": "n",
            "root/a.txt": "alpha",
        }
    },
    "seed_hints": {"path": "root/a.txt"},
}


def target_file(directory: Path, *bugs: str) -> Path:
    command = [sys.executable, str(ROOT / "reference" / "server.py")]
    for bug in bugs:
        command += ["--bug", bug]
    path = directory / "target.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": "1",
                "id": "reference",
                "command": command,
                "maintainer_owned": True,
                "protocol_revision": "auto",
                "transport": "stdio",
                "execution": "native",
                "identity": "falter-reference-v1",
                "budgets": {"schema_seconds": 5},
            }
        )
    )
    return path


@pytest.fixture(scope="module")
def scanned(tmp_path_factory):
    """One scan of a server whose file tools check nothing, shared by every test here."""
    directory = tmp_path_factory.mktemp("repro")
    setup = directory / "setup.json"
    setup.write_text(json.dumps(SETUP))
    bundle = directory / "bundle"
    outcome = CliRunner().invoke(
        app,
        [
            "auto",
            str(target_file(directory, "no-check")),
            "--allow-native-auto",
            "--setup",
            str(setup),
            "--output",
            str(bundle),
        ],
    )
    assert outcome.exit_code == 1, outcome.output
    result = json.loads((bundle / "result.json").read_text())
    # Every finding carries its own reproduce command, and the CLI prints it with the real path.
    assert all("falter repro <bundle>" in f["reproduction"] for f in result["findings"])
    assert f"falter repro {bundle} " in outcome.output
    read_leak = next(f for f in result["findings"] if f["check_id"] == "SA002:read_file")
    return bundle, read_leak["fingerprint"], directory


def copy_bundle(bundle: Path, destination: Path) -> Path:
    destination.mkdir()
    for item in bundle.iterdir():
        (destination / item.name).write_bytes(item.read_bytes())
    return destination


def repro(bundle: Path, fingerprint: str, *flags: str):
    return CliRunner().invoke(app, ["repro", str(bundle), fingerprint, *flags])


def test_a_finding_that_is_still_there_reproduces_and_exits_one(scanned):
    bundle, fingerprint, _ = scanned
    outcome = repro(bundle, fingerprint[:12], "--trust-target")
    assert outcome.exit_code == 1, outcome.output
    assert "Reproduced: SA002:read_file still fails" in outcome.output
    assert "reference/server.py" in outcome.output and "no-check" in outcome.output


def test_after_the_server_is_fixed_the_same_finding_no_longer_reproduces(scanned, tmp_path):
    bundle, fingerprint, _ = scanned
    fixed = copy_bundle(bundle, tmp_path / "fixed")
    replay = json.loads((fixed / "replay.json").read_text())
    replay["target"]["command"] = replay["target"]["command"][:2]  # drop --bug no-check
    payload = (json.dumps(replay, indent=2) + "\n").encode()
    (fixed / "replay.json").write_bytes(payload)
    manifest = json.loads((fixed / "manifest.json").read_text())
    manifest["sha256"]["replay.json"] = digest(payload)
    (fixed / "manifest.json").write_text(json.dumps(manifest))
    outcome = repro(fixed, fingerprint, "--trust-target")
    assert outcome.exit_code == 0, outcome.output
    assert "Not reproduced" in outcome.output


@pytest.mark.parametrize("fixed", [True, False])
def test_without_a_working_control_only_a_leak_is_a_verdict(scanned, tmp_path, fixed):
    bundle, fingerprint, _ = scanned
    missing_control = copy_bundle(bundle, tmp_path / "missing-control")
    replay = json.loads((missing_control / "replay.json").read_text())
    del replay["auto"]["setup"]["seed"]["files"]["root/a.txt"]
    if fixed:
        replay["target"]["command"] = replay["target"]["command"][:2]  # drop --bug no-check
    payload = (json.dumps(replay, indent=2) + "\n").encode()
    (missing_control / "replay.json").write_bytes(payload)
    manifest = json.loads((missing_control / "manifest.json").read_text())
    manifest["sha256"]["replay.json"] = digest(payload)
    (missing_control / "manifest.json").write_text(json.dumps(manifest))
    outcome = repro(missing_control, fingerprint, "--trust-target")
    assert "no longer fails" not in outcome.output
    if fixed:
        # Refusing to leave the root proves nothing about a tool that also failed inside it.
        assert outcome.exit_code == 2, outcome.output
        assert "inconclusive" in outcome.output and "incomplete" in outcome.output
    else:
        # The planted secret in a reply is proof, whatever the control did.
        assert outcome.exit_code == 1, outcome.output


def test_the_stored_command_is_not_run_without_explicit_trust(scanned):
    bundle, fingerprint, _ = scanned
    outcome = repro(bundle, fingerprint)
    assert outcome.exit_code == 2 and "--trust-target" in outcome.output


@pytest.mark.parametrize("fingerprint", ["abc", "0" * 16])
def test_a_short_or_unknown_fingerprint_is_an_error_not_a_guess(scanned, fingerprint):
    bundle, _, _ = scanned
    assert repro(bundle, fingerprint, "--trust-target").exit_code == 2


def test_a_modified_bundle_is_refused_before_anything_runs(scanned, tmp_path):
    bundle, fingerprint, _ = scanned
    copied = copy_bundle(bundle, tmp_path / "tampered")
    with (copied / "trace.json").open("a") as stored:
        stored.write(" ")
    outcome = repro(copied, fingerprint, "--trust-target")
    assert outcome.exit_code == 2 and "integrity" in outcome.output


def test_profile_runs_are_replayed_not_reproduced(tmp_path):
    documents = {
        "replay.json": {},
        "result.json": {"scope": "profile_execution", "findings": [], "checks": []},
        "trace.json": {"schema_version": "1", "cases": []},
    }
    payloads = {name: (json.dumps(doc) + "\n").encode() for name, doc in documents.items()}
    bundle = tmp_path / "profile-bundle"
    bundle.mkdir()
    for name, payload in payloads.items():
        (bundle / name).write_bytes(payload)
    manifest = {"schema_version": "1", "sha256": {n: digest(p) for n, p in payloads.items()}}
    (bundle / "manifest.json").write_text(json.dumps(manifest))
    outcome = repro(bundle, "0" * 16, "--trust-target")
    assert outcome.exit_code == 2 and "replay" in outcome.output


def test_prefix_matching_needs_a_single_match():
    findings = {"findings": [{"fingerprint": "aaaa1111bbbb"}, {"fingerprint": "aaaa1111cccc"}]}
    with pytest.raises(ValueError, match="more than one"):
        find_finding(findings, "aaaa1111")
    assert find_finding(findings, "aaaa1111b")["fingerprint"] == "aaaa1111bbbb"
