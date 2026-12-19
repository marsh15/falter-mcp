import json

import pytest
from test_vertical_slice import target_file
from typer.testing import CliRunner

from falter.cli import app

INPUT = "https://schemas.example.invalid/input"
OUTPUT = "https://schemas.example.invalid/output"


@pytest.mark.release_acceptance
@pytest.mark.parametrize("mode,expected_exit", [("fixed", 0), ("invalid-output", 1)])
def test_offline_resources_cover_inspection_preflight_output_and_replay(
    tmp_path, mode, expected_exit
):
    from test_vertical_slice import PROFILE

    config, script = target_file(tmp_path, mode)
    script.write_text(
        script.read_text()
        .replace(
            '"inputSchema": {',
            '"inputSchema": {"$ref": ' + json.dumps(INPUT) + ",",
        )
        .replace(
            '"outputSchema": {',
            '"outputSchema": {"$ref": ' + json.dumps(OUTPUT) + ",",
        )
    )
    selected = json.loads(config.read_text())
    selected["schema_resources"] = {
        INPUT: {"type": "object", "required": ["content"]},
        OUTPUT: {"type": "object", "required": ["bytes"]},
    }
    config.write_text(json.dumps(selected))
    runner = CliRunner()
    inspection = tmp_path / "inspection"
    result = runner.invoke(app, ["run", str(config), "--output", str(inspection)])
    assert result.exit_code == 0, result.output
    inspected = json.loads((inspection / "result.json").read_text())
    assert inspected["tools_exercised"] == []
    assert all(check["outcome"] == "pass" for check in inspected["checks"])
    bundle = tmp_path / "bundle"
    result = runner.invoke(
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
    assert result.exit_code == expected_exit, result.output
    recorded = json.loads((bundle / "replay.json").read_text())
    assert recorded["target"]["schema_resources"] == selected["schema_resources"]
    result = runner.invoke(
        app,
        [
            "replay",
            str(bundle),
            "--trust-target",
            "--output",
            str(tmp_path / "replay"),
        ],
    )
    assert result.exit_code == expected_exit, result.output


def test_bad_operator_resource_blocks_without_a_server_finding(tmp_path):
    from test_vertical_slice import PROFILE

    config, script = target_file(tmp_path, "fixed")
    script.write_text(
        script.read_text().replace(
            '"inputSchema": {',
            '"inputSchema": {"$ref": ' + json.dumps(INPUT) + ",",
        )
    )
    selected = json.loads(config.read_text())
    selected["schema_resources"] = {INPUT: {"type": "not-a-type"}}
    config.write_text(json.dumps(selected))
    bundle = tmp_path / "bundle"
    result = CliRunner().invoke(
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
    assert result.exit_code == 2, result.output
    recorded = json.loads((bundle / "result.json").read_text())
    assert recorded["tools_exercised"] == []
    assert recorded["checks"][0]["outcome"] == "blocked"
    assert recorded["findings"] == []
