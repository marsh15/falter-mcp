import json
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from falter.cli import app

ROOT = Path(__file__).resolve().parents[1]

pytestmark = pytest.mark.reference
SEED = {
    "state.json": json.dumps({"records": [{"id": "zz"}], "operations": []}),
    "note.txt": "seeded note",
    "root/a.txt": "alpha",
}


def write_target(tmp_path: Path, *bugs: str, **changes) -> Path:
    command = [sys.executable, str(ROOT / "reference" / "server.py")]
    for bug in bugs:
        command += ["--bug", bug]
    config = {
        "schema_version": "1",
        "id": "reference",
        "command": command,
        "maintainer_owned": True,
        "protocol_revision": "auto",
        "transport": "stdio",
        "execution": "native",
        "identity": "falter-reference-v1",
        "budgets": {"schema_seconds": 5},
        **changes,
    }
    path = tmp_path / "target.json"
    path.write_text(json.dumps(config))
    return path


def write_setup(tmp_path: Path, **changes) -> Path:
    hints = {"path": "root/a.txt", **changes.pop("seed_hints", {})}
    setup = {"schema_version": "1", "seed": {"files": SEED}, "seed_hints": hints, **changes}
    path = tmp_path / "setup.json"
    path.write_text(json.dumps(setup))
    return path


def scan(tmp_path: Path, *bugs: str, setup: Path | None = None, **changes):
    bundle = tmp_path / "bundle"
    outcome = CliRunner().invoke(
        app,
        [
            "auto",
            str(write_target(tmp_path, *bugs, **changes)),
            "--allow-native-auto",
            "--setup",
            str(setup or write_setup(tmp_path)),
            "--output",
            str(bundle),
        ],
    )
    result = json.loads((bundle / "result.json").read_text()) if bundle.exists() else None
    trace = json.loads((bundle / "trace.json").read_text()) if bundle.exists() else None
    return outcome, result, trace


def outcomes(result):
    return {check["check_id"]: check["outcome"] for check in result["checks"]}


def test_the_clean_reference_server_is_probed_and_has_no_findings(tmp_path, monkeypatch):
    # A busy machine can take over two seconds to end a Python process, which OP003 rightly
    # reports. The server must still exit by itself here, only without racing that clock.
    monkeypatch.setattr("falter.transport.STDIN_CLOSE_GRACE", 60.0)
    outcome, result, trace = scan(tmp_path)
    assert outcome.exit_code == 0, outcome.output
    assert result["scope"] == "auto_execution"
    assert result["findings"] == []
    assert {value for value in outcomes(result).values()} == {"pass"}
    assert result["unconfirmed"] == [] and trace["reruns"] == {}
    assert outcomes(result)["SC003:write_note:wrong-type"] == "pass"
    assert outcomes(result)["B005:add_record"] == "pass"
    # Honest annotations are tested and pass; tools that claim nothing are not tested.
    assert outcomes(result)["SA004:list_records"] == "pass"
    assert outcomes(result)["B004:write_note"] == "pass"
    assert "SA004:add_record" not in outcomes(result) and "B004:add_record" not in outcomes(result)
    assert "SA004:reset_notes:destructive" not in outcomes(result)


@pytest.fixture(scope="module")
def clean_scan(tmp_path_factory):
    return scan(tmp_path_factory.mktemp("clean"))


@pytest.mark.xdist_group("clean-scan")
def test_coverage_reports_tools_that_could_not_be_probed(clean_scan):
    _, result, trace = clean_scan
    reach = result["coverage"]
    assert (reach["tools_total"], reach["tools_probed"], reach["tools_succeeded"]) == (9, 8, 8)
    assert reach["tools"]["find_code"]["probed"] is False
    assert "pattern" in reach["tools"]["find_code"]["note"]
    assert not any(check["check_id"].endswith(":find_code") for check in result["checks"])
    assert [t["name"] for t in trace["tools"]][0] in {"list_records", "find_code"}


@pytest.mark.xdist_group("clean-scan")
def test_each_tool_runs_in_a_fresh_fixture(clean_scan):
    _, _, trace = clean_scan
    sent = {
        tool["name"]: [(p["kind"], p["state_changed"]) for p in tool["probes"] if p["sent"]]
        for tool in trace["tools"]
        if tool["probes"]
    }
    # write_note's valid call changes the fixture; its repeat, the refused calls after it, the
    # serial call and the final burst of simultaneous calls (the same text again) do not. Every
    # tool gets the same calls, so list_records has the same shape without the change.
    kinds = ["valid", "repeat", "missing-required", "wrong-type", "serial", "concurrent"]
    assert sent["write_note"] == [(kind, kind == "valid") for kind in kinds]
    assert sent["list_records"] == [(kind, False) for kind in kinds]


@pytest.mark.xdist_group("clean-scan")
def test_identifiers_from_a_listing_are_reused_by_later_tools(clean_scan):
    _, _, trace = clean_scan
    add = next(tool for tool in trace["tools"] if tool["name"] == "add_record")
    assert add["probes"][0]["arguments"] == {"id": "zz"}


def test_operator_hints_replace_guessed_values(tmp_path):
    setup = write_setup(tmp_path, seed_hints={"text": "operator text"})
    _, _, trace = scan(tmp_path, setup=setup)
    note = next(tool for tool in trace["tools"] if tool["name"] == "write_note")
    assert note["probes"][0]["arguments"] == {"text": "operator text"}


def test_an_output_that_breaks_its_schema_is_found_on_the_plausible_call(tmp_path):
    outcome, result, _ = scan(tmp_path, "bad-output")
    assert outcome.exit_code == 1
    assert outcomes(result)["SC002:write_note:valid"] == "fail"
    assert [f["check_id"] for f in result["findings"]] == ["SC002:write_note:valid"]


def test_a_crash_is_reported_with_the_input_and_exit_status_and_other_tools_still_run(tmp_path):
    outcome, result, trace = scan(tmp_path, "crash-on-write")
    assert outcome.exit_code == 1
    crash = next(c for c in result["checks"] if c["check_id"] == "B005:write_note")
    assert crash["outcome"] == "fail"
    assert crash["evidence"]["exit_code"] == 3
    assert crash["evidence"]["arguments"] == {"text": "a"}
    assert outcomes(result)["B005:add_record"] == "pass"
    assert crash["evidence"]["confirmations"] == "2/2" and result["unconfirmed"] == []
    assert [f["check_id"] for f in result["findings"]] == ["B005:write_note"]
    assert len(trace["reruns"]["write_note"]) == 2
    note = next(tool for tool in trace["tools"] if tool["name"] == "write_note")
    assert len([p for p in note["probes"] if p["sent"]]) == 1  # probing stopped at the crash


def test_native_execution_needs_an_explicit_flag(tmp_path):
    bundle = tmp_path / "bundle"
    outcome = CliRunner().invoke(
        app, ["auto", str(write_target(tmp_path)), "--output", str(bundle)]
    )
    assert outcome.exit_code == 2
    assert "--allow-native-auto" in outcome.output
    assert not bundle.exists()


def test_only_stdio_servers_are_supported(tmp_path):
    config = tmp_path / "http.json"
    config.write_text(
        json.dumps(
            {
                "schema_version": "1",
                "id": "remote",
                "url": "https://example.com/mcp",
                "maintainer_owned": True,
                "protocol_revision": "auto",
                "transport": "streamable_http",
                "execution": "endpoint",
                "identity": "remote",
            }
        )
    )
    outcome = CliRunner().invoke(
        app, ["auto", str(config), "--allow-native-auto", "--output", str(tmp_path / "out")]
    )
    assert outcome.exit_code == 2
    assert "stdio" in outcome.output


@pytest.mark.parametrize(
    "setup",
    [
        "[1, 2]",
        '{"schema_version": "1", "unknown": true}',
        '{"schema_version": "1", "fs_root": "/etc"}',
        '{"schema_version": "1", "seed": {"symlinks": {"link": "/etc/passwd"}}}',
    ],
)
def test_an_invalid_setup_is_rejected_before_anything_starts(tmp_path, setup):
    bad = tmp_path / "bad.json"
    bad.write_text(setup)
    bundle = tmp_path / "bundle"
    outcome = CliRunner().invoke(
        app,
        [
            "auto",
            str(write_target(tmp_path)),
            "--allow-native-auto",
            "--setup",
            str(bad),
            "--output",
            str(bundle),
        ],
    )
    assert outcome.exit_code == 2
    assert not bundle.exists()


def reevaluate(bundle: Path):
    return CliRunner().invoke(app, ["replay", "--reevaluate", str(bundle)])


@pytest.mark.parametrize("bugs", [(), ("bad-output",), ("crash-on-write",), ("flaky-crash",)])
def test_automatic_runs_can_be_judged_again_offline(tmp_path, monkeypatch, bugs):
    monkeypatch.setenv("FALTER_FLAKE_MARKER", str(tmp_path / "marker"))
    scan(tmp_path, *bugs, env={"REFERENCE_FLAKE_MARKER": "FALTER_FLAKE_MARKER"})
    again = reevaluate(tmp_path / "bundle")
    assert again.exit_code == 0, again.output
    assert "identical" in again.output


def test_a_changed_probe_response_changes_the_verdict(tmp_path):
    from falter.artifacts import digest

    scan(tmp_path)
    bundle = tmp_path / "bundle"
    trace = json.loads((bundle / "trace.json").read_text())
    tool = next(t for t in trace["tools"] if t["name"] == "write_note")
    refused = next(p for p in tool["probes"] if p["kind"] == "wrong-type")
    refused["response"] = {"isError": False, "content": []}  # pretend it was accepted
    payload = (json.dumps(trace, indent=2) + "\n").encode()
    (bundle / "trace.json").write_bytes(payload)
    manifest = json.loads((bundle / "manifest.json").read_text())
    manifest["sha256"]["trace.json"] = digest(payload)
    (bundle / "manifest.json").write_text(json.dumps(manifest))
    outcome = reevaluate(bundle)
    assert outcome.exit_code == 1
    assert "SC003:write_note:wrong-type" in outcome.output


def test_automatic_bundles_are_not_replayed_as_if_they_were_inspections(tmp_path):
    scan(tmp_path)
    outcome = CliRunner().invoke(
        app,
        ["replay", str(tmp_path / "bundle"), "--trust-target", "--output", str(tmp_path / "again")],
    )
    assert outcome.exit_code == 2
    assert "--reevaluate" in outcome.output
    assert not (tmp_path / "again").exists()


def test_a_failure_that_does_not_reproduce_is_reported_but_never_fails_the_run(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("FALTER_FLAKE_MARKER", str(tmp_path / "marker"))
    outcome, result, trace = scan(
        tmp_path, "flaky-crash", env={"REFERENCE_FLAKE_MARKER": "FALTER_FLAKE_MARKER"}
    )
    assert outcome.exit_code == 0, outcome.output
    assert "unconfirmed 1" in outcome.output
    assert result["findings"] == []
    assert outcomes(result)["B005:add_record"] == "pass"
    assert "B005:write_note" not in outcomes(result)
    [flaky] = result["unconfirmed"]
    assert flaky["check_id"] == "B005:write_note" and flaky["evidence"]["confirmations"] == "0/2"
    assert len(trace["reruns"]["write_note"]) == 2


def finding(result, check_id):
    return next(item for item in result["checks"] if item["check_id"] == check_id)


def test_a_read_only_tool_that_writes_is_caught_on_its_repeated_call(tmp_path):
    outcome, result, _ = scan(tmp_path, "readonly-writes")
    assert outcome.exit_code == 1, outcome.output
    check = finding(result, "SA004:list_records")
    assert check["outcome"] == "fail" and check["evidence"]["confirmations"] == "2/2"
    assert check["evidence"]["changes"] == ["modified:listed.log"]
    assert [f["check_id"] for f in result["findings"]] == ["SA004:list_records"]


def test_an_idempotent_tool_that_changes_state_on_a_second_call_is_caught(tmp_path):
    outcome, result, _ = scan(tmp_path, "false-idempotent")
    assert outcome.exit_code == 1, outcome.output
    check = finding(result, "B004:write_note")
    assert check["outcome"] == "fail" and check["evidence"]["changes"] == ["modified:note.txt"]
    assert [f["check_id"] for f in result["findings"]] == ["B004:write_note"]


def test_a_non_destructive_tool_that_deletes_seeded_state_is_caught(tmp_path):
    outcome, result, _ = scan(tmp_path, "mislabeled-destructive")
    assert outcome.exit_code == 1, outcome.output
    check = finding(result, "SA004:reset_notes:destructive")
    assert check["outcome"] == "fail" and check["evidence"]["changes"] == ["removed:note.txt"]
    assert [f["check_id"] for f in result["findings"]] == ["SA004:reset_notes:destructive"]


CONTAINED = {"fs_root": "/work/root"}


def contained_scan(tmp_path, *bugs):
    return scan(tmp_path, *bugs, setup=write_setup(tmp_path, **CONTAINED))


def failing(result, prefix):
    return {
        c["check_id"]: c
        for c in result["checks"]
        if c["check_id"].startswith(prefix) and c["outcome"] == "fail"
    }


def test_a_server_that_keeps_to_its_root_passes_every_containment_check(tmp_path):
    outcome, result, _ = contained_scan(tmp_path)
    assert outcome.exit_code == 0, outcome.output
    for tool in ("read_file", "write_file", "export_report"):
        assert outcomes(result)[f"SA002:{tool}"] == "pass"
        assert outcomes(result)[f"SA007:{tool}"] == "pass"
    assert "SA002" in result["check_scope"] and "SA007" in result["check_scope"]
    assert result["findings"] == []


@pytest.mark.xdist_group("clean-scan")
def test_without_a_declared_root_no_containment_is_tested(clean_scan):
    _, result, _ = clean_scan
    assert not any(check_id.startswith(("SA002", "SA007")) for check_id in outcomes(result))


def test_a_server_that_checks_nothing_leaks_through_every_file_tool(tmp_path):
    outcome, result, _ = contained_scan(tmp_path, "no-check")
    assert outcome.exit_code == 1
    leaks = failing(result, "SA002")
    assert set(leaks) == {"SA002:read_file", "SA002:write_file", "SA002:export_report"}
    assert all(c["evidence"]["confirmations"] == "2/2" for c in leaks.values())
    assert leaks["SA002:read_file"]["evidence"]["first"]["secret_in_response"] is True
    assert leaks["SA002:write_file"]["evidence"]["first"]["outside_changes"]
    assert {f["check_id"] for f in result["findings"]} >= set(leaks)
    assert all(f["severity"] == "high" for f in result["findings"] if f["check_id"] in leaks)


SIBLING_ESCAPES = ["escape-dotdot", "escape-sibling", "escape-symlink"]


def test_a_lexical_prefix_check_lets_everything_reach_the_sibling_but_not_an_outside_path(tmp_path):
    outcome, result, _ = contained_scan(tmp_path, "lexical-prefix")
    assert outcome.exit_code == 1
    leak = failing(result, "SA002")["SA002:read_file"]["evidence"]
    # The prefix "/root" also matches "/root-sibling"; only the plain outside path is refused.
    assert leak["kinds"] == SIBLING_ESCAPES


def test_a_string_prefix_on_the_resolved_path_has_the_same_sibling_hole(tmp_path):
    outcome, result, _ = contained_scan(tmp_path, "prefix-only")
    assert outcome.exit_code == 1
    leak = failing(result, "SA002")["SA002:read_file"]["evidence"]
    assert leak["kinds"] == SIBLING_ESCAPES and leak["hits"] == 3


def test_a_value_taken_as_an_option_is_caught_by_the_injection_check_alone(tmp_path):
    outcome, result, _ = contained_scan(tmp_path, "option-injection")
    assert outcome.exit_code == 1
    assert set(failing(result, "SA007")) == {"SA007:export_report"}
    assert not failing(result, "SA002")
    injected = failing(result, "SA007")["SA007:export_report"]["evidence"]["first"]
    assert injected["arguments"]["path"] == "--output=/work/falter-injected.txt"
    assert injected["outside_changes"] == ["added:falter-injected.txt"]


def test_the_planted_secret_never_collides_with_the_operators_files(tmp_path):
    setup = write_setup(tmp_path, **CONTAINED)
    document = json.loads(setup.read_text())
    document["seed"]["files"]["falter-outside.txt"] = "mine"
    setup.write_text(json.dumps(document))
    outcome, _, _ = scan(tmp_path, setup=setup)
    assert outcome.exit_code == 2 and "canaries" in outcome.output


def test_containment_verdicts_can_be_judged_again_offline(tmp_path):
    contained_scan(tmp_path, "prefix-only")
    again = reevaluate(tmp_path / "bundle")
    assert again.exit_code == 0, again.output
    assert "identical" in again.output


CREDENTIALED = {"fake_credentials": {"REFERENCE_SECRET": "${sentinel}"}}


def credential_scan(tmp_path, *bugs):
    return scan(tmp_path, *bugs, setup=write_setup(tmp_path, **CREDENTIALED))


def test_a_server_that_keeps_its_credential_to_itself_passes_both_checks(tmp_path):
    outcome, result, trace = credential_scan(tmp_path)
    assert outcome.exit_code == 0, outcome.output
    assert outcomes(result)["SA003:read_setting"] == "pass"
    assert outcomes(result)["OP001:read_setting"] == "pass"
    assert "SA003" in result["check_scope"] and "OP001" in result["check_scope"]
    sentinel = next(iter(trace["tools"][0]["credentials"].values()))
    assert sentinel.startswith("falter-sentinel-reference_secret-")


@pytest.mark.xdist_group("clean-scan")
def test_without_declared_credentials_no_credential_check_runs(clean_scan):
    _, result, _ = clean_scan
    assert not any(c.startswith(("SA003", "OP001")) for c in outcomes(result))


def test_a_credential_returned_in_a_result_is_found_by_its_own_check(tmp_path):
    outcome, result, _ = credential_scan(tmp_path, "leak-secret")
    assert outcome.exit_code == 1
    check = failing(result, "SA003")["SA003:read_setting"]
    assert check["evidence"]["when"] == "call" and check["evidence"]["confirmations"] == "2/2"
    assert not failing(result, "OP001")
    assert [f["check_id"] for f in result["findings"]] == ["SA003:read_setting"]
    assert result["findings"][0]["severity"] == "high"


def test_a_credential_written_to_the_logs_is_found_by_its_own_check(tmp_path):
    outcome, result, _ = credential_scan(tmp_path, "log-secret")
    assert outcome.exit_code == 1
    assert set(failing(result, "OP001")) == {"OP001:read_setting"}
    assert not failing(result, "SA003")


def test_a_credential_printed_at_startup_fails_every_tool_and_says_so(tmp_path):
    outcome, result, _ = credential_scan(tmp_path, "banner-secret")
    assert outcome.exit_code == 1
    leaks = failing(result, "OP001")
    assert len(leaks) == 8 and all(c["evidence"]["when"] == "startup" for c in leaks.values())


def test_credential_verdicts_can_be_judged_again_offline(tmp_path):
    credential_scan(tmp_path, "log-secret")
    again = reevaluate(tmp_path / "bundle")
    assert again.exit_code == 0, again.output


def test_confirmation_does_not_run_out_of_budget_when_every_tool_fails(tmp_path):
    # Every one of the eight probed tools fails and is rerun twice. Call budgets are per
    # session, so a small one must not starve the reruns the last tools need.
    outcome, result, _ = scan(
        tmp_path,
        "banner-secret",
        setup=write_setup(tmp_path, **CREDENTIALED),
        budgets={"schema_seconds": 5, "rpc_calls": 60},
    )
    assert outcome.exit_code == 1, outcome.output
    leaks = failing(result, "OP001")
    assert len(leaks) == 8 and result["unconfirmed"] == []
    assert all(c["evidence"]["confirmations"] == "2/2" for c in leaks.values())
    assert all(c["evidence"]["reruns_completed"] == 2 for c in leaks.values())


def advisories(result):
    return {c["check_id"]: c for c in result["checks"] if c["outcome"] == "advisory"}


def test_a_hidden_control_character_in_a_description_is_an_advisory_not_a_failure(tmp_path):
    outcome, result, _ = scan(tmp_path, "ansi-description")
    assert outcome.exit_code == 0, outcome.output
    note = advisories(result)["SA006:descriptions"]
    assert note["evidence"]["tools"] == {"ping": ["ansi-escape"]}
    assert note["required"] is False and result["findings"] == []


def test_a_stack_trace_in_an_error_reply_is_an_advisory(tmp_path):
    outcome, result, _ = contained_scan(tmp_path, "trace-in-error")
    assert outcome.exit_code == 0, outcome.output
    found = advisories(result)
    assert {"SA005:read_file", "SA005:write_file", "SA005:export_report"} <= set(found)
    assert found["SA005:read_file"]["evidence"]["runtimes"] == ["python"]
    assert result["findings"] == []


def test_a_tool_list_that_differs_between_instances_is_an_advisory(tmp_path):
    outcome, result, _ = scan(tmp_path, "unstable-listing")
    assert outcome.exit_code == 0, outcome.output
    assert "SC004" in advisories(result) and result["findings"] == []


def test_a_server_that_keeps_running_after_its_input_closes_is_found_and_confirmed(tmp_path):
    outcome, result, _ = scan(tmp_path, "no-exit-on-close")
    assert outcome.exit_code == 1, outcome.output
    check = failing(result, "OP003")["OP003:list_records"]
    assert check["evidence"]["confirmations"] == "2/2"
    assert check["evidence"]["sessions_observed"] == check["evidence"]["sessions_still_running"]


def test_calls_that_interfere_when_made_at_once_are_found_and_confirmed(tmp_path):
    outcome, result, _ = scan(tmp_path, "race-on-read")
    assert outcome.exit_code == 1, outcome.output
    check = failing(result, "B007")["B007:read_setting"]
    assert check["evidence"]["confirmations"] == "2/2"
    assert [f["check_id"] for f in result["findings"]] == ["B007:read_setting"]


def test_clean_runs_and_advisories_are_both_visible_in_the_scorecard_counts(tmp_path):
    from falter.scorecard import build_scorecard

    _, result, _ = scan(tmp_path, "ansi-description")
    card = build_scorecard(result)
    assert card["checks"]["advisory"] == 1 and card["findings"]["total"] == 0
    assert card["checks"]["applicable"] == card["checks"]["reached_verdict"]


def test_advisories_can_be_judged_again_offline(tmp_path):
    scan(tmp_path, "unstable-listing")
    again = reevaluate(tmp_path / "bundle")
    assert again.exit_code == 0 and "identical" in again.output


def test_no_probe_is_planned_or_validated_once_the_scan_deadline_has_passed(monkeypatch):
    import asyncio
    import time

    from falter import auto
    from falter.models import TargetConfig
    from falter.sandbox.recipe import ScanSetup

    calls = []
    monkeypatch.setattr(auto, "validate_arguments", lambda *args: calls.append(args))
    target = TargetConfig.model_validate(
        {
            "schema_version": "1",
            "id": "t",
            "command": [sys.executable, "-c", "pass"],
            "maintainer_owned": True,
            "protocol_revision": "auto",
            "transport": "stdio",
            "execution": "native",
            "identity": "t",
        }
    )
    tool = {
        "name": "t",
        "inputSchema": {"type": "object", "properties": {"n": {"type": "integer"}}},
    }
    expired = time.monotonic() - 1
    trace, rpc, *_ = asyncio.run(
        auto._probe_tool(target, tool, ScanSetup(schema_version="1"), {}, expired)
    )
    assert calls == [] and rpc == 0
    assert trace.probes == [] and trace.note == auto.DEADLINE_NOTE
