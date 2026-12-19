import json
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from falter.cli import app

ROOT = Path(__file__).resolve().parents[1]
PROFILE = ROOT / "examples" / "profile.json"


def target_file(tmp_path: Path, mode: str) -> tuple[Path, Path]:
    script = tmp_path / "file_writer.py"
    source = (ROOT / "examples" / "file_writer.py").read_text()
    script.write_text(source.replace('"File written"', 'os.environ["FALTER_FIXTURE"]'))
    config = tmp_path / "target.json"
    config.write_text(
        json.dumps(
            {
                "schema_version": "1",
                "id": "demo",
                "command": [sys.executable, str(script), mode],
                "maintainer_owned": True,
                "protocol_revision": "2025-11-25",
                "transport": "stdio",
                "budgets": {"schema_seconds": 5},
                "execution": "native",
                "identity": "falter-demo-v2",
            }
        )
    )
    return config, script


def result(bundle: Path) -> dict:
    return json.loads((bundle / "result.json").read_text())


@pytest.mark.vertical_slice
def test_broken_run_and_replay_use_fresh_fixtures(tmp_path: Path):
    target, _ = target_file(tmp_path, "broken")
    runner = CliRunner()
    first, replay = tmp_path / "first", tmp_path / "replay"
    run = runner.invoke(
        app, ["run", str(target), "--profile", str(PROFILE), "--exercise", "--output", str(first)]
    )
    assert run.exit_code == 1, run.output
    check = result(first)["checks"][0]
    assert check["outcome"] == "fail"
    assert check["evidence"]["expected"] == {"note.txt": "hello Falter\n"}
    assert check["evidence"]["observed"] == {"note.txt": "corrupted\n"}
    assert check["evidence"]["response"]["isError"] is False
    repeated = runner.invoke(app, ["replay", str(first), "--trust-target", "--output", str(replay)])
    assert repeated.exit_code == 1, repeated.output
    replay_check = result(replay)["checks"][0]
    assert replay_check["evidence"]["observed"] == check["evidence"]["observed"]
    assert (
        replay_check["evidence"]["response"]["content"] != check["evidence"]["response"]["content"]
    )


@pytest.mark.vertical_slice
def test_fixed_inspection_and_exercise_consent(tmp_path: Path):
    target, _ = target_file(tmp_path, "fixed")
    runner = CliRunner()
    inspection = tmp_path / "inspection"
    run = runner.invoke(app, ["run", str(target), "--output", str(inspection)])
    assert run.exit_code == 0, run.output
    data = result(inspection)
    assert data["scope"] == "inspection"
    assert data["tools_inspected"] == ["write_file"]
    assert data["tools_exercised"] == []
    refused = runner.invoke(app, ["run", str(target), "--profile", str(PROFILE)])
    assert refused.exit_code == 2
    fixed = runner.invoke(
        app,
        [
            "run",
            str(target),
            "--profile",
            str(PROFILE),
            "--exercise",
            "--output",
            str(tmp_path / "fixed"),
        ],
    )
    assert fixed.exit_code == 0, fixed.output
    assert result(tmp_path / "fixed")["checks"][0]["outcome"] == "pass"


@pytest.mark.vertical_slice
def test_replay_rejects_tampering_and_changed_target(tmp_path: Path):
    target, script = target_file(tmp_path, "fixed")
    runner = CliRunner()
    bundle = tmp_path / "bundle"
    run = runner.invoke(
        app, ["run", str(target), "--profile", str(PROFILE), "--exercise", "--output", str(bundle)]
    )
    assert run.exit_code == 0, run.output
    saved = (bundle / "result.json").read_text()
    (bundle / "result.json").write_text(saved + " ")
    assert runner.invoke(app, ["replay", str(bundle), "--trust-target"]).exit_code == 2
    (bundle / "result.json").write_text(saved)
    script.write_text(script.read_text() + "\n# changed\n")
    assert runner.invoke(app, ["replay", str(bundle), "--trust-target"]).exit_code == 2


@pytest.mark.vertical_slice
def test_demo_output_defect_leaves_filesystem_contract_intact(tmp_path: Path):
    target, _ = target_file(tmp_path, "invalid-output")
    bundle = tmp_path / "output-defect"
    invocation = CliRunner().invoke(
        app, ["run", str(target), "--profile", str(PROFILE), "--exercise", "--output", str(bundle)]
    )
    assert invocation.exit_code == 1, invocation.output
    checks = result(bundle)["checks"]
    assert checks[0]["outcome"] == "pass"
    assert checks[1]["check_id"] == "SC002:write-content"
    assert checks[1]["outcome"] == "fail"


@pytest.mark.vertical_slice
@pytest.mark.parametrize("content", ['{"count":', '{"count": true}'])
def test_json_postcondition_failures_produce_findings_and_replay(tmp_path: Path, content: str):
    target, _ = target_file(tmp_path, "fixed")
    profile = json.loads(PROFILE.read_text())
    profile["scenarios"][0]["arguments"]["content"] = content
    profile["scenarios"][0]["expected_files"] = {}
    profile["scenarios"][0]["expected_json_files"] = {"note.txt": {"count": 1}}
    selected = tmp_path / "profile.json"
    selected.write_text(json.dumps(profile))
    runner = CliRunner()
    bundle = tmp_path / "bundle"
    invocation = runner.invoke(
        app, ["run", str(target), "--profile", str(selected), "--exercise", "--output", str(bundle)]
    )
    assert invocation.exit_code == 1, invocation.output
    checks = result(bundle)["checks"]
    assert checks[0]["check_id"] == "B001:write-content"
    assert checks[0]["outcome"] == "fail"
    assert checks[1]["outcome"] == "pass"
    assert result(bundle)["findings"][0]["check_id"] == "B001:write-content"
    repeated = runner.invoke(
        app, ["replay", str(bundle), "--trust-target", "--output", str(tmp_path / "replay")]
    )
    assert repeated.exit_code == 1, repeated.output
