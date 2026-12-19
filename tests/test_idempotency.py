"""Idempotency is an explicit operation contract, with independent effect evidence."""

import json
import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from falter.cli import app
from falter.models import Profile

ROOT = Path(__file__).resolve().parents[1]


def profile():
    return json.loads((ROOT / "examples/idempotency-profile.json").read_text())


@pytest.mark.compatibility
@pytest.mark.parametrize("revision", ["2025-11-25", "2026-07-28"])
@pytest.mark.parametrize(
    "mode,allow_rejection,expected_exit",
    [
        ("fixed", False, 0),
        ("duplicate-effect", False, 1),
        ("reject-repeat", False, 1),
        ("reject-repeat", True, 0),
    ],
)
def test_repeat_preserves_one_effect_even_when_responses_differ(
    tmp_path,
    revision,
    mode,
    allow_rejection,
    expected_exit,
):
    target = json.loads(
        subprocess.check_output(
            [
                sys.executable,
                str(ROOT / "examples/configure_demo.py"),
                mode,
                "--kind",
                "state",
                "--revision",
                revision,
            ]
        )
    )
    target["budgets"] = {"schema_seconds": 5}
    config = tmp_path / "target.json"
    selected = tmp_path / "profile.json"
    config.write_text(json.dumps(target))
    configured = profile()
    configured["scenarios"][0]["allow_repeat_rejection"] = allow_rejection
    selected.write_text(json.dumps(configured))
    bundle = tmp_path / "bundle"
    runner = CliRunner()
    execution = runner.invoke(
        app,
        [
            "run",
            str(config),
            "--profile",
            str(selected),
            "--exercise",
            "--output",
            str(bundle),
        ],
    )
    assert execution.exit_code == expected_exit, execution.output
    data = json.loads((bundle / "result.json").read_text())
    check = data["checks"][0]
    assert check["check_id"] == "B002:same-operation"
    assert check["outcome"] == ("pass" if expected_exit == 0 else "fail")
    expected_scope = ["SC002", "B002"]
    if revision == "2026-07-28":
        expected_scope.extend(["P003", "P004"])
    assert data["check_scope"] == expected_scope
    assert check["evidence"]["repeat_rejection_allowed"] is allow_rejection
    assert check["evidence"]["expected_rejection"] is (None if allow_rejection else False)
    assert all(item["outcome"] in {"pass", "not_applicable"} for item in data["checks"][1:])
    responses = [item["response"].get("structuredContent") for item in check["evidence"]["calls"]]
    expected_repeat = None if mode == "reject-repeat" else {"created": mode == "duplicate-effect"}
    assert responses == [{"created": True}, expected_repeat]
    assert check["evidence"]["operation_identity"] == {
        "parameter": "operation_id",
        "value": "synthetic-operation",
    }
    repeated = runner.invoke(
        app,
        [
            "replay",
            str(bundle),
            "--trust-target",
            "--output",
            str(tmp_path / "replay"),
        ],
    )
    assert repeated.exit_code == execution.exit_code, repeated.output


@pytest.mark.parametrize(
    "problem",
    [
        "no-repeat",
        "extra-call",
        "different-tool",
        "different-arguments",
        "different-key",
        "missing-key",
        "empty-key",
        "numeric-key",
        "invalid-input",
        "output-only",
        "bool-number",
        "different-continuations",
    ],
)
def test_idempotency_requires_one_explicit_repeated_operation(problem):
    selected = profile()
    scenario = selected["scenarios"][0]
    follow_up = scenario["follow_up_calls"][0]
    if problem == "no-repeat":
        scenario["follow_up_calls"] = []
    elif problem == "extra-call":
        scenario["follow_up_calls"].append(dict(follow_up, id="third"))
    elif problem == "different-tool":
        selected["tool_allowlist"].append("other")
        follow_up["tool"] = "other"
    elif problem == "different-arguments":
        follow_up["arguments"]["value"] = "changed"
    elif problem == "different-key":
        follow_up["arguments"]["operation_id"] = "another-operation"
    elif problem == "missing-key":
        scenario["idempotency_key"] = "missing"
    elif problem in {"empty-key", "numeric-key"}:
        value = "" if problem == "empty-key" else 1
        scenario["arguments"]["operation_id"] = value
        follow_up["arguments"]["operation_id"] = value
    elif problem == "invalid-input":
        scenario["argument_mode"] = "invalid"
    elif problem == "output-only":
        scenario["output_only"] = True
    elif problem == "bool-number":
        scenario["arguments"]["value"] = True
        follow_up["arguments"]["value"] = 1
    else:
        follow_up["continuations"] = [{"request": "different"}]
    with pytest.raises(ValidationError):
        Profile(**selected)


def test_without_declared_idempotency_the_sequence_remains_a_postcondition():
    selected = profile()
    selected["scenarios"][0].pop("idempotency_key")
    assert Profile(**selected).scenarios[0].behavior_check_id() == "B001:same-operation"


def test_repeat_rejection_policy_requires_an_idempotency_contract():
    selected = profile()
    selected["scenarios"][0].pop("idempotency_key")
    selected["scenarios"][0]["allow_repeat_rejection"] = True
    with pytest.raises(ValidationError):
        Profile(**selected)


def test_rejected_initial_operation_cannot_confirm_an_idempotency_defect(tmp_path):
    target = tmp_path / "target.json"
    target.write_text(
        json.dumps(
            {
                "schema_version": "1",
                "id": "state",
                "maintainer_owned": True,
                "identity": "falter-state-demo-v1",
                "protocol_revision": "2025-11-25",
                "transport": "stdio",
                "execution": "native",
                "command": [sys.executable, str(ROOT / "examples/state_server.py"), "fixed"],
                "budgets": {"schema_seconds": 5},
            }
        )
    )
    configured = profile()
    configured["seed_files"]["state.json"] = '{"records":[{"id":"new","value":"first"}]}'
    selected = tmp_path / "profile.json"
    selected.write_text(json.dumps(configured))
    bundle = tmp_path / "bundle"
    execution = CliRunner().invoke(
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
    assert execution.exit_code == 2, execution.output
    data = json.loads((bundle / "result.json").read_text())
    assert data["checks"][0]["outcome"] == "inconclusive"
    assert not data["findings"]
