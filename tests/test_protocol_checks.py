import asyncio
import json
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from falter.cli import app
from falter.models import Outcome
from falter.reevaluate import reevaluate
from falter.wire import MODERN, name_problems, protocol_checks, summarize_results

FIXTURE = Path(__file__).parent / "fixtures" / "modern_target.py"


def message(**result):
    return json.dumps({"jsonrpc": "2.0", "id": 1, "result": result})


GOOD_LIST = message(tools=[], resultType="complete", ttlMs=0, cacheScope="public")
GOOD_CALL = message(content=[], resultType="complete")


def test_results_are_summarized_by_shape_and_non_results_are_skipped():
    summary = summarize_results(
        [
            GOOD_LIST,
            GOOD_CALL,
            message(supportedVersions=["2026-07-28"], resultType="complete"),
            message(protocolVersion="2025-11-25", capabilities={}),
            message(resultType="input_required", inputRequests={}),
            json.dumps({"jsonrpc": "2.0", "method": "notifications/message"}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "error": {"code": -32601}}),
            "not json",
        ]
    )
    assert [item["kind"] for item in summary] == [
        "tools/list",
        "tools/call",
        "discover",
        "initialize",
        "tools/call",
    ]
    assert summary[0]["ttlMs"] == 0 and summary[0]["cacheScope"] == "public"


def test_the_modern_rules_are_not_applied_to_the_older_revision():
    bare = summarize_results([message(tools=[]), message(content=[])])
    assert protocol_checks("2025-11-25", bare) == []
    assert protocol_checks(None, bare) == []
    assert {c.outcome for c in protocol_checks(MODERN, bare)} == {Outcome.FAIL}


def test_compliant_results_pass_both_checks_with_a_scenario_suffix():
    checks = protocol_checks(MODERN, summarize_results([GOOD_LIST, GOOD_CALL]), ":write")
    assert {c.check_id: c.outcome for c in checks} == {
        "P003:write": Outcome.PASS,
        "P004:write": Outcome.PASS,
    }


@pytest.mark.parametrize(
    ("listing", "failing"),
    [
        (message(tools=[], ttlMs=0, cacheScope="public"), "P003"),
        (message(tools=[], resultType="done", ttlMs=0, cacheScope="public"), "P003"),
        (message(tools=[], resultType="complete", cacheScope="public"), "P004"),
        (message(tools=[], resultType="complete", ttlMs=-1, cacheScope="public"), "P004"),
        (message(tools=[], resultType="complete", ttlMs="soon", cacheScope="public"), "P004"),
        (message(tools=[], resultType="complete", ttlMs=True, cacheScope="public"), "P004"),
        (message(tools=[], resultType="complete", ttlMs=5), "P004"),
        (message(tools=[], resultType="complete", ttlMs=5, cacheScope="global"), "P004"),
    ],
)
def test_each_kind_of_bad_result_fails_exactly_its_own_check(listing, failing):
    checks = {c.check_id: c for c in protocol_checks(MODERN, summarize_results([listing]))}
    assert checks[failing].outcome == Outcome.FAIL
    assert all(c.outcome == Outcome.PASS for name, c in checks.items() if name != failing)


def test_a_result_without_resultType_in_a_call_is_also_caught():
    checks = protocol_checks(MODERN, summarize_results([GOOD_LIST, message(content=[])]))
    assert {c.check_id: c.outcome for c in checks}["P003"] == Outcome.FAIL


def test_nothing_received_means_no_verdict():
    assert protocol_checks(MODERN, []) == []
    assert [c.check_id for c in protocol_checks(MODERN, summarize_results([GOOD_CALL]))] == ["P003"]


def test_tool_names_are_judged_against_the_specs_should_rules():
    ok = [{"name": n} for n in ("getUser", "DATA_EXPORT_v2", "admin.tools.list", "a" * 128)]
    assert name_problems(ok) == {}
    problems = name_problems(
        [{"name": "has space"}, {"name": "a" * 129}, {"name": ""}, {"name": "dup"}, {"name": "dup"}]
    )
    assert set(problems) == {"has space", "a" * 129, "", "dup"}
    assert problems["dup"] == ["duplicate"]


def run_mode(tmp_path, mode):
    config = tmp_path / "target.json"
    config.write_text(
        json.dumps(
            {
                "schema_version": "1",
                "id": "modern",
                "command": [sys.executable, str(FIXTURE), mode],
                "maintainer_owned": True,
                "protocol_revision": "2026-07-28",
                "transport": "stdio",
                "execution": "native",
                "identity": "modern-test",
                "budgets": {"schema_seconds": 15},
            }
        )
    )
    bundle = tmp_path / "bundle"
    outcome = CliRunner().invoke(app, ["run", str(config), "--output", str(bundle)])
    result = json.loads((bundle / "result.json").read_text())
    states = {
        c["check_id"]: c["outcome"]
        for c in result["checks"]
        if not c["check_id"].startswith("SC001")
    }
    return outcome, result, states, bundle


def test_a_conforming_modern_server_passes_both_checks(tmp_path):
    outcome, result, states, _ = run_mode(tmp_path, "clean")
    assert outcome.exit_code == 0, outcome.output
    assert states == {"P001/P002": "pass", "P003": "pass", "P004": "pass", "P005": "pass"}
    assert "SC006" not in states


@pytest.mark.parametrize(
    ("mode", "check", "exit_code"),
    [
        # The SDK refuses these listings, but Falter reads the raw reply, so each is a plain
        # failure (exit 1) and not an incomplete run.
        ("no-result-type", "P003", 1),
        ("no-ttl", "P004", 1),
        ("bad-scope", "P004", 1),
        ("negative-ttl", "P004", 1),
    ],
)
def test_a_missing_or_bad_field_is_named_even_when_the_sdk_rejects_the_result(
    tmp_path, mode, check, exit_code
):
    outcome, result, states, _ = run_mode(tmp_path, mode)
    assert outcome.exit_code == exit_code, outcome.output
    assert states[check] == "fail"
    assert check in {finding["check_id"] for finding in result["findings"]}


def test_bad_tool_names_are_an_advisory_that_does_not_fail_the_run(tmp_path):
    outcome, result, states, _ = run_mode(tmp_path, "bad-names")
    assert outcome.exit_code == 0, outcome.output
    assert states["SC006"] == "advisory"
    note = next(c for c in result["checks"] if c["check_id"] == "SC006")
    assert note["evidence"]["tools"] == {
        "bad name!": ["length or characters"],
        "ok_tool": ["duplicate"],
    }
    assert note["required"] is False and result["findings"] == []


@pytest.mark.parametrize("mode", ["no-result-type", "no-ttl", "bad-names", "clean"])
def test_these_verdicts_can_be_judged_again_offline(tmp_path, mode):
    *_, bundle = run_mode(tmp_path, mode)
    again = asyncio.run(reevaluate(bundle))
    assert again["identical"], again["differences"]


def test_hostile_raw_results_cannot_break_the_wire_checks():
    from falter.wire import name_problems, protocol_checks, summarize_results

    huge = '{"result": {"tools": [], "resultType": "complete", "ttlMs": 1' + "0" * 400
    huge += ', "cacheScope": "public"}}'
    results = protocol_checks("2026-07-28", summarize_results([huge, "[" * 200_000]))
    assert [(c.check_id, c.outcome.value) for c in results] == [("P003", "pass"), ("P004", "pass")]
    assert name_problems([{"name": "tool\n"}]) == {"tool\n": ["length or characters"]}
