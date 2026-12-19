import asyncio
import json
from pathlib import Path

from test_runner import make_target

from falter.models import Profile, Scenario
from falter.runner import run


def test_output_only_missing_contract_cannot_pass(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("FALTER_TEST_RUNNER_SECRET", "private-runner-value")
    profile = Profile(
        schema_version="1",
        id="output",
        version="1",
        target_identity="test",
        tool_allowlist=["test"],
        scenarios=[Scenario(id="one", tool="test", arguments={}, output_only=True)],
    )
    result = asyncio.run(run(make_target(tmp_path), profile, tmp_path / "out"))
    assert result["exit_code"] == 2
    assert result["check_scope"] == ["SC002"]
    assert result["checks"][0]["check_id"] == "SC002:one"
    assert result["checks"][0]["outcome"] == "blocked"


def test_output_only_valid_and_invalid_structured_results(tmp_path: Path):
    from test_output_contracts import files
    from typer.testing import CliRunner

    from falter.cli import app

    for mode, expected in (("valid", 0), ("wrong_output", 1)):
        directory = tmp_path / mode
        directory.mkdir()
        target, profile_path, _ = files(directory, mode)
        data = json.loads(profile_path.read_text())
        data["scenarios"][0]["expected_files"] = {}
        data["scenarios"][0]["output_only"] = True
        profile_path.write_text(json.dumps(data))
        bundle = directory / "bundle"
        invocation = CliRunner().invoke(
            app,
            [
                "run",
                str(target),
                "--profile",
                str(profile_path),
                "--exercise",
                "--output",
                str(bundle),
            ],
        )
        assert invocation.exit_code == expected, invocation.output
        result = json.loads((bundle / "result.json").read_text())
        assert len(result["checks"]) == 1
        assert result["checks"][0]["check_id"] == "SC002:write"
        assert result["check_scope"] == ["SC002"]
