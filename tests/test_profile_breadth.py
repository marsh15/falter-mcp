import json
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from falter.cli import app

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.compatibility
@pytest.mark.parametrize("revision", ["2025-11-25", "2026-07-28"])
@pytest.mark.parametrize("demo", ["file", "state", "fetch"])
@pytest.mark.parametrize("mode", ["fixed", "broken"])
def test_controlled_profiles_and_fresh_replay(tmp_path: Path, revision: str, demo: str, mode: str):
    config = tmp_path / "target.json"
    config.write_text(
        json.dumps(
            {
                "schema_version": "1",
                "id": demo,
                "command": [
                    sys.executable,
                    str(
                        ROOT
                        / "examples"
                        / ("file_writer.py" if demo == "file" else f"{demo}_server.py")
                    ),
                    mode,
                ],
                "maintainer_owned": True,
                "protocol_revision": revision,
                "transport": "stdio",
                "budgets": {"schema_seconds": 5},
                "execution": "native",
                "identity": "falter-demo-v2" if demo == "file" else f"falter-{demo}-demo-v1",
            }
        )
    )
    profile = ROOT / "examples" / ("profile.json" if demo == "file" else f"{demo}-profile.json")
    bundle = tmp_path / "bundle"
    runner = CliRunner()
    execution = runner.invoke(
        app, ["run", str(config), "--profile", str(profile), "--exercise", "--output", str(bundle)]
    )
    assert execution.exit_code == (0 if mode == "fixed" else 1), execution.output
    data = json.loads((bundle / "result.json").read_text())
    check = next(item for item in data["checks"] if item["check_id"].startswith("B001"))
    assert check["outcome"] == ("pass" if mode == "fixed" else "fail")
    replay = runner.invoke(
        app, ["replay", str(bundle), "--trust-target", "--output", str(tmp_path / "replay")]
    )
    assert replay.exit_code == execution.exit_code, replay.output
    replay_data = json.loads((tmp_path / "replay" / "result.json").read_text())
    replay_check = next(
        item for item in replay_data["checks"] if item["check_id"].startswith("B001")
    )
    assert replay_check["outcome"] == check["outcome"]
    if demo == "fetch":
        assert (
            replay_check["evidence"]["observed"]["requests"]
            == check["evidence"]["observed"]["requests"]
        )
        recorded = json.loads((bundle / "replay.json").read_text())
        assert recorded["profile"]["scenarios"][0]["arguments"]["base_url"] == "${fixture_http}"


@pytest.mark.release_acceptance
@pytest.mark.compatibility
@pytest.mark.parametrize("revision", ["2025-11-25", "2026-07-28"])
@pytest.mark.parametrize("mode", ["fixed", "wrong-read"])
def test_state_workflow_checks_reads_and_persistent_crud(tmp_path, revision, mode):
    import subprocess

    from jsonschema import Draft202012Validator

    from falter.schemas import export_schemas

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
    config.write_text(json.dumps(target))
    profile = ROOT / "examples/state-workflow-profile.json"
    bundle = tmp_path / "bundle"
    runner = CliRunner()
    execution = runner.invoke(
        app,
        [
            "run",
            str(config),
            "--profile",
            str(profile),
            "--exercise",
            "--output",
            str(bundle),
        ],
    )
    assert execution.exit_code == (0 if mode == "fixed" else 1), execution.output
    data = json.loads((bundle / "result.json").read_text())
    check = data["checks"][0]
    assert check["outcome"] == ("pass" if mode == "fixed" else "fail")
    # The wrong-read mutant leaves the correct persisted state and valid output shapes.
    assert check["evidence"]["observed"]["fixture"] == check["evidence"]["expected"]["fixture"]
    assert all(item["outcome"] == "pass" for item in data["checks"][1:])
    assert len(check["evidence"]["calls"]) == 7
    assert data["tools_exercised"] == [
        "create_record",
        "delete_record",
        "read_record",
        "update_record",
    ]
    replay = runner.invoke(
        app,
        [
            "replay",
            str(bundle),
            "--trust-target",
            "--output",
            str(tmp_path / "replay"),
        ],
    )
    assert replay.exit_code == execution.exit_code, replay.output
    repeated = json.loads((tmp_path / "replay/result.json").read_text())
    assert repeated["checks"][0]["evidence"]["observed"] == check["evidence"]["observed"]
    export_schemas(tmp_path / "schemas")
    for kind in ("profile", "replay"):
        schema = json.loads((tmp_path / "schemas" / f"{kind}-v1.schema.json").read_text())
        artifact = json.loads(
            (profile if kind == "profile" else bundle / "replay.json").read_text()
        )
        Draft202012Validator(schema).validate(artifact)
