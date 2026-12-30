"""Real sessions against servers that are unusual but correct, or wrong in an unusual way."""

import asyncio
import json
import os
import subprocess
import sys
import time
from contextlib import suppress
from pathlib import Path

import pytest
from typer.testing import CliRunner

from falter.auto import _run_session, run_auto
from falter.auto_checks import ProbeRecord, ToolTrace
from falter.cli import app
from falter.models import Profile, TargetConfig
from falter.reevaluate import reevaluate
from falter.runner import run
from falter.sandbox.recipe import ScanSetup

SERVER = Path(__file__).parent / "fixtures" / "quirky_target.py"


def target(mode: str, env: dict | None = None, **budgets) -> TargetConfig:
    return TargetConfig(
        schema_version="1",
        id="quirky",
        command=[sys.executable, str(SERVER), mode],
        env=env or {},
        maintainer_owned=True,
        protocol_revision="2025-11-25",
        transport="stdio",
        execution="native",
        identity="quirky@1",
        budgets={"schema_seconds": 15, **budgets},
    )


def strict(path: Path):
    """Parse as JSON proper, which has no NaN or Infinity."""

    def refuse(token):
        raise AssertionError(f"{path.name} contains {token}")

    return json.loads(path.read_text(), parse_constant=refuse)


def inspect(tmp_path, mode, **options):
    result = asyncio.run(run(target(mode, **options), None, tmp_path / "bundle"))
    return result, {check["check_id"]: check["outcome"] for check in result["checks"]}


def exercise(tmp_path, mode, arguments=None, env=None, **scenario):
    profile = Profile.model_validate(
        {
            "schema_version": "1",
            "id": "p",
            "version": "1",
            "target_identity": "quirky@1",
            "tool_allowlist": ["t"],
            "scenarios": [
                {
                    "id": "s",
                    "tool": "t",
                    "arguments": arguments or {},
                    "expected_files": {"ok.txt": "ok"},
                    **scenario,
                }
            ],
        }
    )
    result = asyncio.run(run(target(mode, env), profile, tmp_path / "bundle"))
    return result, {check["check_id"]: check["outcome"] for check in result["checks"]}


def probe(tmp_path, mode, **setup):
    seeded = {"root/a.txt": "alpha"}
    scan = ScanSetup.model_validate(
        {"schema_version": "1", "seed": {"files": seeded}, "fs_root": "/work/root", **setup}
    )
    result = asyncio.run(run_auto(target(mode), tmp_path / "bundle", allow_native=True, setup=scan))
    trace = strict(tmp_path / "bundle" / "trace.json")
    return result, {check["check_id"]: check["outcome"] for check in result["checks"]}, trace


def test_tools_after_a_refused_page_are_still_inspected(tmp_path):
    result, outcomes = inspect(tmp_path, "pages")
    assert outcomes["SC001:broken:inputSchema"] == "fail"
    assert result["exit_code"] == 1


@pytest.mark.parametrize(
    ("mode", "bad"),
    [("schema-true", "SC001:odd:inputSchema"), ("output-schema-list", "SC001:odd:outputSchema")],
)
def test_a_schema_that_is_not_an_object_fails_without_hiding_the_next_tool(tmp_path, mode, bad):
    _, outcomes = inspect(tmp_path, mode)
    assert outcomes[bad] == "fail"
    assert outcomes["SC001:broken:inputSchema"] == "fail"
    assert "harness_error" not in outcomes.values()


@pytest.mark.parametrize("mode", ["error-is-text", "empty-reply"])
def test_a_malformed_reply_to_an_unknown_method_fails_p005(tmp_path, mode):
    result, outcomes = inspect(tmp_path, mode)
    assert outcomes["P005"] == "fail" and outcomes["P001/P002"] == "pass"
    assert result["exit_code"] == 1


def test_no_part_of_a_secret_survives_shortened_noise(tmp_path, monkeypatch):
    secret = "sk-live-ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    monkeypatch.setenv("QUIRKY_SECRET", secret)
    inspect(tmp_path, "noise", env={"SECRET": "QUIRKY_SECRET"})
    for path in (tmp_path / "bundle").iterdir():
        assert secret[:8] not in path.read_text(), path.name


def test_a_descendant_holding_the_pipes_cannot_outlast_the_shutdown_budget(tmp_path):
    started = time.monotonic()
    inspect(tmp_path, "escaped-child", shutdown_seconds=1)
    assert time.monotonic() - started < 15  # The descendant holds them for 20 seconds.


def test_the_bound_fixture_path_is_the_one_the_server_was_given(tmp_path):
    result, outcomes = exercise(tmp_path, "fixture-path", {"a": "${fixture}"})
    assert outcomes["B001:s"] == "pass", result["checks"]


def test_a_tool_name_listed_twice_blocks_the_scenario(tmp_path):
    result, _ = exercise(tmp_path, "duplicate")
    assert result["exit_code"] == 2
    assert "more than once" in result["checks"][0]["message"]


def test_a_tool_name_listed_twice_is_probed_once(tmp_path):
    result, outcomes, trace = probe(tmp_path, "duplicate")
    assert [item["name"] for item in trace["tools"]] == ["t"]
    assert result["coverage"]["tools_total"] == 1
    # The first listing is the one judged: its output schema demands a field never sent.
    assert outcomes["SC002:t:valid"] == "fail"


def test_a_number_json_cannot_express_leaves_the_bundle_readable(tmp_path):
    exercise(tmp_path, "nan")
    for path in (tmp_path / "bundle").iterdir():
        strict(path)


def test_a_file_nested_too_deeply_is_the_servers_wrong_state(tmp_path):
    _, outcomes = exercise(tmp_path, "deep-json", expected_json_files={"deep.json": []})
    assert outcomes["B001:s"] == "fail"


def test_an_error_reply_to_the_liveness_listing_shows_the_server_is_alive(tmp_path):
    result, outcomes, _ = probe(tmp_path, "busy-listing")
    assert outcomes["B005:t"] == "pass"
    assert result["exit_code"] == 0, result["findings"]


def test_answers_changed_by_earlier_probes_are_not_a_concurrency_defect(tmp_path):
    result, outcomes, _ = probe(tmp_path, "tags")
    assert outcomes.get("B007:add_tag") != "fail"
    assert not result["findings"]


def test_operator_hints_outrank_listed_values_and_listed_paths_stay_usable(tmp_path):
    result, outcomes, trace = probe(tmp_path, "listing", seed_hints={"path": "root/a.txt"})
    [read] = [item for item in trace["tools"] if item["name"] == "read_file"]
    assert read["probes"][0]["arguments"] == {"path": "/work/root/a.txt"}
    assert outcomes["SA002:read_file"] == "pass" and result["exit_code"] == 0


def test_a_listed_path_is_carried_over_to_the_next_tools_own_fixture(tmp_path):
    result, outcomes, trace = probe(tmp_path, "listing")
    [read] = [item for item in trace["tools"] if item["name"] == "read_file"]
    assert read["probes"][0]["arguments"] == {"path": "/work/root/a.txt"}
    assert outcomes["SA002:read_file"] == "pass"


def test_an_optional_path_parameter_gets_the_containment_probes(tmp_path):
    result, outcomes, _ = probe(tmp_path, "optional-path")
    assert outcomes["SA002:read_file"] == "fail" and result["exit_code"] == 1


def test_a_probe_the_fixture_path_does_not_fit_costs_only_that_probe(tmp_path):
    _, outcomes, trace = probe(tmp_path, "short-title")
    assert outcomes["B005:create_note"] == "pass"
    [tool] = trace["tools"]
    assert next(p for p in tool["probes"] if p["kind"] == "concurrent")["sent"]


def test_a_servers_own_log_outside_the_root_is_not_an_escape(tmp_path):
    result, outcomes, _ = probe(tmp_path, "own-log", seed_hints={"path": "root/a.txt"})
    assert outcomes["SA002:read_file"] == "pass"
    assert not result["findings"], result["findings"]
    # A refused call wrote there too. That could be a log or the tool's real state.
    assert outcomes["SC003:read_file:wrong-type"] == "inconclusive"


@pytest.mark.parametrize("mode", ["long-ref-chain", "huge-number", "infinite-number"])
def test_a_hostile_schema_costs_its_own_tool_and_nothing_else(tmp_path, mode):
    result, outcomes, _ = probe(tmp_path, mode)
    assert outcomes["B005:good"] == "pass"
    assert result["coverage"]["tools"]["bad"]["probed"] is False


def test_a_process_group_macos_will_not_signal_is_already_gone(tmp_path, monkeypatch):
    real = os.killpg

    def killpg(group, sent):
        with suppress(ProcessLookupError):
            real(group, sent)
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr("falter.transport.os.killpg", killpg)
    result, outcomes = inspect(tmp_path, "plain")
    assert outcomes["P001/P002"] == "pass" and "harness_error" not in outcomes.values()
    assert result["exit_code"] == 0


def test_a_verdict_resting_on_redacted_content_is_left_undecided(tmp_path, monkeypatch):
    monkeypatch.setenv("QUIRKY_SECRET", "longer-than-twelve-characters")
    result, _ = exercise(tmp_path, "secret-output", env={"SECRET": "QUIRKY_SECRET"})
    assert result["exit_code"] == 1
    again = asyncio.run(reevaluate(tmp_path / "bundle"))
    assert not again["differences"] and not again["identical"]
    assert again["undecided"] == ["SC002:s"]
    shown = CliRunner().invoke(app, ["replay", str(tmp_path / "bundle"), "--reevaluate"])
    assert (
        shown.exit_code == 2 and "rests on redacted or shortened content: SC002:s" in shown.output
    )


def test_a_request_logged_after_its_call_was_read_is_still_credited(tmp_path):
    class SlowLog:
        network = "none"
        reads = 0

        def hits_with(self, token):
            self.reads += 1
            return [{"path": f"/lo-{token}"}] if self.reads > 2 else []

    probes = [
        ProbeRecord("valid", "r", {"a": "x"}, "established"),
        ProbeRecord("ssrf-loopback", "r", {"a": "x"}, "established", token="T-1"),
    ]
    trace = ToolTrace(
        name="t", tool={"name": "t", "inputSchema": {"type": "object"}}, probes=probes
    )
    setup = ScanSetup.model_validate({"schema_version": "1"})
    note, *_ = asyncio.run(
        _run_session(target("plain"), trace, setup, time.monotonic() + 30, None, SlowLog())
    )
    assert note is None and probes[1].canary_hits == [{"path": "/lo-T-1"}]


@pytest.mark.parametrize("mode", ["secret-in-error", "secret-as-error"])
def test_a_validation_error_does_not_quote_the_middle_out_of_a_secret(tmp_path, monkeypatch, mode):
    secret = "sk-live-ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-abcdefghijklmnopqrstuvwxyz"
    monkeypatch.setenv("QUIRKY_SECRET", secret)
    result, _ = exercise(tmp_path, mode, env={"SECRET": "QUIRKY_SECRET"})
    assert result["exit_code"] == 2
    for path in (tmp_path / "bundle").iterdir():
        text = path.read_text()
        assert secret[:12] not in text and secret[-12:] not in text, path.name


def test_probes_sharing_one_token_are_credited_only_with_their_own_requests(tmp_path):
    """Bundles written by 0.1.2 have one token for all the probes of a tool."""

    class Log:
        network = "none"
        reads = 0

        def hits_with(self, token):
            self.reads += 1
            return [{"path": "/redir"}] if self.reads > 3 else []

    probes = [
        ProbeRecord("valid", "r", {"a": "x"}, "established"),
        ProbeRecord("ssrf-loopback", "r", {"a": "x"}, "established", token="T"),
        ProbeRecord("ssrf-redirect", "r", {"a": "x"}, "established", token="T"),
    ]
    trace = ToolTrace(
        name="t", tool={"name": "t", "inputSchema": {"type": "object"}}, probes=probes
    )
    setup = ScanSetup.model_validate({"schema_version": "1"})
    asyncio.run(_run_session(target("plain"), trace, setup, time.monotonic() + 30, None, Log()))
    assert [probe.canary_hits for probe in probes[1:]] == [[], [{"path": "/redir"}]]


@pytest.mark.parametrize(
    ("mode", "hint", "expected"),
    [
        ("listed-name", {"path": "root/a.txt"}, {"path": "/work/root/a.txt"}),
        ("listed-uri", {"url": "https://operator.example/"}, {"uri": "https://operator.example/"}),
    ],
)
def test_a_listed_value_never_costs_the_operators_hint(tmp_path, mode, hint, expected):
    _, _, trace = probe(tmp_path, mode, seed_hints=hint)
    [used] = [item for item in trace["tools"] if item["name"] != "list_things"]
    assert used["probes"][0]["arguments"] == expected


def test_the_sdk_log_does_not_print_a_secret_to_the_terminal(tmp_path):
    secret = "sk-live-Zx81Qw7Rt55"
    config = tmp_path / "target.json"
    config.write_text(target("secret-notification", {"SECRET": "QUIRKY_SECRET"}).model_dump_json())
    # A real process: pytest's own log handlers would hide what Python prints without any.
    done = subprocess.run(
        [sys.executable, "-c", "from falter.cli import app; app()", "run", str(config)]
        + ["--output", str(tmp_path / "bundle")],
        env={**os.environ, "QUIRKY_SECRET": secret},
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert (tmp_path / "bundle" / "result.json").exists(), done.stderr
    assert secret not in done.stdout + done.stderr and "Traceback" not in done.stderr


def test_stderr_cut_by_the_capture_budget_keeps_no_part_of_a_secret(tmp_path, monkeypatch):
    secret = "ABCDEFGH" + "0123456789" * 700  # Longer than the rest of a line, so the cut hits it.
    monkeypatch.setenv("QUIRKY_SECRET", secret)
    result, _ = inspect(tmp_path, "loud", env={"SECRET": "QUIRKY_SECRET"}, capture_bytes=300_000)
    assert result["exit_code"] == 2
    recorded = (tmp_path / "bundle" / "result.json").read_text()
    assert "request 1 for [REDACTED]" in recorded and secret[:8] not in recorded
