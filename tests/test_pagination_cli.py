import json
import subprocess
import sys
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from test_http_cli import endpoint as endpoint
from test_http_cli import target_json
from typer.testing import CliRunner

from falter.cli import app
from falter.schemas import export_schemas

ROOT = Path(__file__).resolve().parents[1]
PROFILE = ROOT / "examples/pagination-profile.json"


@pytest.mark.compatibility
@pytest.mark.release_acceptance
@pytest.mark.parametrize("revision", ["2025-11-25", "2026-07-28"])
@pytest.mark.parametrize(
    "mode,expected_exit",
    [
        ("fixed", 0),
        ("cursor-loop", 1),
        ("missing-item", 1),
        ("reject-page", 2),
    ],
)
def test_known_dataset_pagination_and_fresh_replay(tmp_path, revision, mode, expected_exit):
    target = json.loads(
        subprocess.check_output(
            [
                sys.executable,
                str(ROOT / "examples/configure_demo.py"),
                "fixed" if mode == "reject-page" else mode,
                "--kind",
                "state",
                "--revision",
                revision,
            ]
        )
    )
    target["command"][-1] = mode
    target["budgets"] = {"schema_seconds": 5}
    config = tmp_path / "target.json"
    config.write_text(json.dumps(target))
    runner = CliRunner()
    bundle = tmp_path / "bundle"
    execution = runner.invoke(
        app,
        [
            "run",
            str(config),
            "--profile",
            str(PROFILE),
            "--exercise",
            "--output",
            str(bundle),
        ],
    )
    assert execution.exit_code == expected_exit, execution.output
    data = json.loads((bundle / "result.json").read_text())
    expected_scope = ["SC002", "B003"]
    if revision == "2026-07-28":
        expected_scope.extend(["P003", "P004"])
    assert data["check_scope"] == expected_scope
    check = data["checks"][0]
    assert check["check_id"] == "B003:complete-dataset"
    assert check["outcome"] == {0: "pass", 1: "fail", 2: "inconclusive"}[expected_exit]
    assert check["evidence"]["observed"]["fixture"] == check["evidence"]["expected"]["fixture"]
    assert all(item["outcome"] in {"pass", "not_applicable"} for item in data["checks"][1:])
    assert bool(data["findings"]) == (expected_exit == 1)
    repeated = runner.invoke(
        app,
        [
            "replay",
            str(bundle),
            "--trust-target",
            "--output",
            str(tmp_path / "replayed"),
        ],
    )
    assert repeated.exit_code == expected_exit, repeated.output
    replay_data = json.loads((tmp_path / "replayed/result.json").read_text())
    assert replay_data["checks"][0]["evidence"]["observed"] == check["evidence"]["observed"]
    export_schemas(tmp_path / "schemas")
    for kind, document in [("profile", PROFILE), ("replay", bundle / "replay.json")]:
        schema = json.loads((tmp_path / "schemas" / f"{kind}-v1.schema.json").read_text())
        Draft202012Validator(schema).validate(json.loads(document.read_text()))


@pytest.mark.compatibility
@pytest.mark.parametrize("revision", ["2025-11-25", "2026-07-28"])
@pytest.mark.parametrize("mode", ["fixed", "cursor-loop", "missing-item"])
def test_http_pagination_uses_fresh_fixture_state(tmp_path, endpoint, revision, mode):
    url, requests = endpoint
    target = target_json(tmp_path, url, revision)
    configured = json.loads(PROFILE.read_text())
    configured["target_identity"] = "test-http"
    scenario = configured["scenarios"][0]
    scenario["arguments"].update(root="${fixture}", defect=mode)
    scenario["follow_up_calls"][0]["arguments"].update(root="${fixture}", defect=mode)
    profile = tmp_path / "profile.json"
    profile.write_text(json.dumps(configured))
    runner = CliRunner()
    bundle = tmp_path / "bundle"
    execution = runner.invoke(
        app,
        [
            "run",
            str(target),
            "--profile",
            str(profile),
            "--exercise",
            "--output",
            str(bundle),
        ],
    )
    assert execution.exit_code == (0 if mode == "fixed" else 1), execution.output
    data = json.loads((bundle / "result.json").read_text())
    assert data["checks"][0]["check_id"] == "B003:complete-dataset"
    assert data["checks"][0]["outcome"] == ("pass" if mode == "fixed" else "fail")
    repeated = runner.invoke(
        app,
        [
            "replay",
            str(bundle),
            "--trust-target",
            "--output",
            str(tmp_path / "replayed"),
        ],
    )
    assert repeated.exit_code == execution.exit_code, repeated.output
    calls = [request for request, _ in requests if request["method"] == "tools/call"]
    roots = [call["params"]["arguments"]["root"] for call in calls]
    assert len(roots) == 4
    assert roots[0] == roots[1] and roots[2] == roots[3]
    assert roots[0] != roots[2]
