"""P005: a request for a method that does not exist is answered with error -32601."""

import asyncio
import json
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from falter.cli import app
from falter.models import Outcome
from falter.reevaluate import reevaluate
from falter.wire import unknown_method_check

FIXTURE = Path(__file__).parent / "fixtures" / "unknown_method_target.py"
METHOD = "falter/unknown-method"


def probe(reply):
    return {"method": METHOD, "reply": reply}


def test_error_32601_passes():
    reply = {"jsonrpc": "2.0", "id": "x", "error": {"code": -32601, "message": "Method not found"}}
    check = unknown_method_check(probe(reply))
    assert check and check.outcome == Outcome.PASS and check.check_id == "P005"
    assert "JSON-RPC 2.0" in check.evidence["basis"]


@pytest.mark.parametrize(
    "reply",
    [
        {"jsonrpc": "2.0", "id": "x", "result": {}},
        {"jsonrpc": "2.0", "id": "x", "error": {"code": -32601}, "result": {}},
        {"jsonrpc": "2.0", "id": "x", "error": "Method not found"},
        {"jsonrpc": "2.0", "id": "x", "error": {"code": "-32601", "message": "no"}},
        {"jsonrpc": "2.0", "id": "x", "error": {"code": True, "message": "no"}},
    ],
)
def test_a_success_or_a_malformed_reply_fails(reply):
    check = unknown_method_check(probe(reply))
    assert check and check.outcome == Outcome.FAIL


@pytest.mark.parametrize("code", [-32602, -32603, -32600, 0, 404])
def test_another_error_code_is_an_advisory_because_the_python_sdk_does_it_too(code):
    reply = {"jsonrpc": "2.0", "id": "x", "error": {"code": code, "message": "no"}}
    check = unknown_method_check(probe(reply))
    assert check and check.outcome == Outcome.ADVISORY and check.required is False
    assert str(code) in check.message


def test_no_answer_is_an_advisory_and_nothing_sent_is_no_check():
    check = unknown_method_check(probe(None))
    assert check and check.outcome == Outcome.ADVISORY and check.required is False
    assert unknown_method_check(None) is None


def inspect(tmp_path, mode):
    config = tmp_path / "target.json"
    config.write_text(
        json.dumps(
            {
                "schema_version": "1",
                "id": "unknown-method",
                "command": [sys.executable, str(FIXTURE), mode],
                "maintainer_owned": True,
                "protocol_revision": "2025-11-25",
                "transport": "stdio",
                "execution": "native",
                "identity": "unknown-method-test",
                "budgets": {"schema_seconds": 15},
            }
        )
    )
    bundle = tmp_path / "bundle"
    outcome = CliRunner().invoke(app, ["run", str(config), "--output", str(bundle)])
    result = json.loads((bundle / "result.json").read_text())
    checks = {c["check_id"]: c for c in result["checks"]}
    return outcome, result, checks, bundle


def test_a_server_that_answers_correctly_passes(tmp_path):
    outcome, _, checks, _ = inspect(tmp_path, "correct")
    assert outcome.exit_code == 0, outcome.output
    assert checks["P005"]["outcome"] == "pass"


def test_a_server_that_answers_an_unknown_method_with_a_result_fails_the_run(tmp_path):
    outcome, result, checks, _ = inspect(tmp_path, "result")
    assert outcome.exit_code == 1, outcome.output
    assert checks["P005"]["outcome"] == "fail"
    assert [f["check_id"] for f in result["findings"]] == ["P005"]


def test_a_server_that_refuses_with_another_code_only_gets_a_note(tmp_path):
    outcome, result, checks, _ = inspect(tmp_path, "wrong-code")
    assert outcome.exit_code == 0, outcome.output
    assert checks["P005"]["outcome"] == "advisory" and result["findings"] == []


def test_a_silent_server_is_only_an_advisory(tmp_path):
    outcome, result, checks, _ = inspect(tmp_path, "silent")
    assert outcome.exit_code == 0, outcome.output
    assert checks["P005"]["outcome"] == "advisory" and result["findings"] == []


def test_a_server_that_exits_on_it_is_an_advisory_not_a_crash_finding(tmp_path):
    outcome, _, checks, _ = inspect(tmp_path, "crash")
    assert outcome.exit_code == 0, outcome.output
    assert checks["P005"]["outcome"] == "advisory"


def test_the_verdict_is_judged_again_from_the_stored_trace(tmp_path):
    _, _, _, bundle = inspect(tmp_path, "result")
    again = asyncio.run(reevaluate(bundle))
    assert again["identical"], again["differences"]


def test_automatic_inspection_findings_do_not_advertise_a_tool_reproduction(tmp_path):
    inspect(tmp_path, "inspection-result")
    bundle = tmp_path / "automatic"
    cli = CliRunner()
    scan = cli.invoke(
        app, ["auto", str(tmp_path / "target.json"), "--allow-native-auto", "--output", str(bundle)]
    )
    assert scan.exit_code == 1, scan.output
    [finding] = json.loads((bundle / "result.json").read_text())["findings"]
    assert finding["check_id"] == "P005" and finding["reproduction"] is None
    assert "inspection evidence in result.json" in scan.output
    answer = cli.invoke(app, ["repro", str(bundle), finding["fingerprint"], "--trust-target"])
    assert answer.exit_code == 2 and "inspection finding" in answer.output
