"""Ordered calls retain one fixture, explicit consent, and complete evidence."""

import json
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from falter.cli import app
from falter.models import Profile

ROOT = Path(__file__).resolve().parents[1]


def sequence_profile():
    return {
        "schema_version": "1",
        "id": "ordered-writes",
        "version": "1",
        "target_identity": "falter-demo-v2",
        "tool_allowlist": ["write_file"],
        "scenarios": [
            {
                "id": "overwrite",
                "tool": "write_file",
                "arguments": {"path": "note.txt", "content": "first"},
                "follow_up_calls": [
                    {
                        "id": "overwrite",
                        "tool": "write_file",
                        "arguments": {"path": "note.txt", "content": "second"},
                    }
                ],
                "expected_files": {"note.txt": "second"},
            }
        ],
    }


def invoke(tmp_path, profile, *, revision="2025-11-25", mode="fixed", rpc_calls=200, script=None):
    target = tmp_path / "target.json"
    target.write_text(
        json.dumps(
            {
                "schema_version": "1",
                "id": "sequence",
                "maintainer_owned": True,
                "identity": "falter-demo-v2",
                "protocol_revision": revision,
                "transport": "stdio",
                "execution": "native",
                "command": [sys.executable, str(script or ROOT / "examples/file_writer.py"), mode],
                "budgets": {"schema_seconds": 5, "rpc_calls": rpc_calls},
            }
        )
    )
    selected = tmp_path / "profile.json"
    selected.write_text(json.dumps(profile))
    bundle = tmp_path / "bundle"
    invocation = CliRunner().invoke(
        app,
        [
            "run",
            str(target),
            "--profile",
            str(selected),
            "--exercise",
            "--output",
            str(bundle),
        ],
    )
    assert (bundle / "result.json").exists(), invocation.output
    return invocation, json.loads((bundle / "result.json").read_text()), bundle


@pytest.mark.compatibility
@pytest.mark.parametrize("revision", ["2025-11-25", "2026-07-28"])
def test_ordered_calls_and_replay_share_fresh_state(tmp_path, revision):
    profile = sequence_profile()
    # Both scenarios must start fresh, even though calls within one share a fixture.
    profile["scenarios"].append(
        {
            "id": "fresh",
            "tool": "write_file",
            "arguments": {"path": "other.txt", "content": "fresh"},
            "expected_files": {"note.txt": None, "other.txt": "fresh"},
        }
    )
    execution, data, bundle = invoke(tmp_path, profile, revision=revision)
    assert execution.exit_code == 0, execution.output
    checks = {check["check_id"]: check for check in data["checks"]}
    assert checks["B001:overwrite"]["evidence"]["observed"] == {"note.txt": "second"}
    assert [item["id"] for item in checks["B001:overwrite"]["evidence"]["calls"]] == [
        "initial",
        "overwrite",
    ]
    assert checks["SC002:overwrite:initial"]["outcome"] == "pass"
    assert checks["SC002:overwrite:overwrite"]["outcome"] == "pass"
    replay = CliRunner().invoke(
        app,
        [
            "replay",
            str(bundle),
            "--trust-target",
            "--output",
            str(tmp_path / "replayed"),
        ],
    )
    assert replay.exit_code == 0, replay.output
    recorded = json.loads((bundle / "replay.json").read_text())
    assert (
        recorded["profile"]["scenarios"][0]["follow_up_calls"]
        == (Profile(**profile).model_dump()["scenarios"][0]["follow_up_calls"])
    )


@pytest.mark.parametrize("problem", ["invalid-input", "missing-tool"])
def test_entire_sequence_is_preflighted_before_any_call(tmp_path, problem):
    profile = sequence_profile()
    follow_up = profile["scenarios"][0]["follow_up_calls"][0]
    if problem == "invalid-input":
        follow_up["arguments"]["content"] = 42
    else:
        follow_up["tool"] = "missing"
        profile["tool_allowlist"].append("missing")
    execution, data, _ = invoke(tmp_path, profile)
    assert execution.exit_code == 2, execution.output
    assert data["tools_exercised"] == []
    assert data["checks"][0]["outcome"] == "blocked"


def test_rejected_call_stops_later_effects_and_fails_contract(tmp_path):
    profile = sequence_profile()
    scenario = profile["scenarios"][0]
    scenario["follow_up_calls"][0]["arguments"]["path"] = "../refused"
    scenario["follow_up_calls"].append(
        {
            "id": "never",
            "tool": "write_file",
            "arguments": {"path": "never.txt", "content": "must not execute"},
        }
    )
    scenario["expected_files"] = {"note.txt": "first", "never.txt": None}
    execution, data, _ = invoke(tmp_path, profile)
    assert execution.exit_code == 1, execution.output
    check = data["checks"][0]
    assert check["outcome"] == "fail"
    assert check["evidence"]["observed"] == scenario["expected_files"]
    assert len(check["evidence"]["calls"]) == 2
    assert check["evidence"]["planned_calls"] == 3
    assert not any(check["check_id"].endswith(":never") for check in data["checks"])


def test_each_completed_call_receives_output_validation(tmp_path):
    execution, data, _ = invoke(tmp_path, sequence_profile(), mode="invalid-output")
    assert execution.exit_code == 1, execution.output
    assert data["checks"][0]["outcome"] == "pass"
    assert [finding["check_id"] for finding in data["findings"]] == [
        "SC002:overwrite:initial",
        "SC002:overwrite:overwrite",
    ]


def test_sequence_exhausting_shared_rpc_budget_is_incomplete(tmp_path):
    execution, data, _ = invoke(tmp_path, sequence_profile(), rpc_calls=2)
    assert execution.exit_code == 2, execution.output
    assert any(check["outcome"] == "inconclusive" for check in data["checks"])
    assert not data["findings"]


@pytest.mark.parametrize(
    "problem", ["not-allowed", "duplicate", "reserved", "invalid", "output-only", "too-many"]
)
def test_ambiguous_or_unapproved_sequences_are_rejected(problem):
    profile = sequence_profile()
    scenario = profile["scenarios"][0]
    follow_up = scenario["follow_up_calls"][0]
    if problem == "not-allowed":
        follow_up["tool"] = "unapproved"
    elif problem == "duplicate":
        scenario["follow_up_calls"].append(follow_up.copy())
    elif problem == "reserved":
        follow_up["id"] = "initial"
    elif problem == "invalid":
        scenario["argument_mode"] = "invalid"
    elif problem == "output-only":
        scenario["output_only"] = True
    else:
        scenario["follow_up_calls"] = [dict(follow_up, id=str(index)) for index in range(32)]
    with pytest.raises(ValidationError):
        Profile(**profile)


def test_call_evidence_ids_cannot_collide_between_scenarios():
    profile = sequence_profile()
    profile["scenarios"].append(
        {
            "id": "overwrite:initial",
            "tool": "write_file",
            "arguments": {},
            "expected_files": {"note.txt": None},
        }
    )
    with pytest.raises(ValidationError, match="check IDs"):
        Profile(**profile)


@pytest.mark.parametrize("correct", [True, False])
def test_known_call_results_are_checked_beyond_the_output_schema(tmp_path, correct):
    profile = sequence_profile()
    profile["scenarios"][0]["expected_results"] = {
        "initial": {"path": "note.txt", "bytes": 5},
        "overwrite": {"path": "note.txt", "bytes": 6 if correct else 7},
    }
    execution, data, _ = invoke(tmp_path, profile)
    assert execution.exit_code == (0 if correct else 1), execution.output
    check = data["checks"][0]
    assert check["outcome"] == ("pass" if correct else "fail")
    assert check["evidence"]["observed"]["structured_results"]["overwrite"]["bytes"] == 6
    assert all(check["outcome"] == "pass" for check in data["checks"][1:])


def test_expected_results_distinguish_boolean_and_number(tmp_path):
    profile = sequence_profile()
    profile["scenarios"][0]["arguments"]["content"] = "x"
    profile["scenarios"][0]["expected_results"] = {
        "initial": {"path": "note.txt", "bytes": True},
    }
    execution, data, _ = invoke(tmp_path, profile)
    assert execution.exit_code == 1, execution.output
    assert data["checks"][0]["outcome"] == "fail"


def test_missing_structured_content_cannot_satisfy_an_empty_object_expectation(tmp_path):
    script = tmp_path / "missing_content.py"
    script.write_text(
        (ROOT / "examples/file_writer.py")
        .read_text()
        .replace(
            '"structuredContent": {',
            '"ignoredContent": {',
        )
    )
    profile = sequence_profile()
    profile["scenarios"][0]["expected_results"] = {"initial": {}}
    execution, data, _ = invoke(tmp_path, profile, script=script)
    assert execution.exit_code == 1, execution.output
    check = data["checks"][0]
    assert check["outcome"] == "fail"
    assert check["evidence"]["observed"]["fixture"] == {"note.txt": "second"}
    assert check["evidence"]["observed"]["structured_results"] == {}


@pytest.mark.parametrize("problem", ["missing-call", "output-only", "invalid-input"])
def test_result_expectations_cannot_be_ignored(problem):
    profile = sequence_profile()
    scenario = profile["scenarios"][0]
    scenario["expected_results"] = {"initial": {"bytes": 5}}
    if problem == "missing-call":
        scenario["expected_results"] = {"unknown": {}}
    else:
        scenario["follow_up_calls"] = []
        if problem == "output-only":
            scenario["expected_files"] = {}
            scenario["output_only"] = True
        else:
            scenario["argument_mode"] = "invalid"
    with pytest.raises(ValidationError):
        Profile(**profile)
