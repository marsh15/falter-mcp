import json
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from falter.cli import app

TARGET = Path(__file__).parent / "fixtures" / "schema_contract_target.py"


def files(tmp_path: Path, mode: str, *, invalid: bool = False) -> tuple[Path, Path, Path]:
    marker = tmp_path / "called"
    target = tmp_path / "target.json"
    target.write_text(
        json.dumps(
            {
                "schema_version": "1",
                "id": "contract-target",
                "command": [sys.executable, str(TARGET.resolve()), mode, str(marker)],
                "maintainer_owned": True,
                "protocol_revision": "2025-11-25",
                "transport": "stdio",
                "budgets": {"schema_seconds": 5},
                "execution": "native",
                "identity": "contract-target-v1",
            }
        )
    )
    profile = tmp_path / "profile.json"
    profile.write_text(
        json.dumps(
            {
                "schema_version": "1",
                "id": "contract-profile",
                "version": "1",
                "target_identity": "contract-target-v1",
                "tool_allowlist": ["write_file"],
                "seed_files": {},
                "scenarios": [
                    {
                        "id": "write",
                        "tool": "write_file",
                        "arguments": {"path": "note.txt", "content": 123 if invalid else "hello"},
                        "expected_files": {"note.txt": "hello"},
                    }
                ],
            }
        )
    )
    return target, profile, marker


def run(tmp_path: Path, mode: str, *, invalid: bool = False):
    target, profile, marker = files(tmp_path, mode, invalid=invalid)
    bundle = tmp_path / "bundle"
    invocation = CliRunner().invoke(
        app, ["run", str(target), "--profile", str(profile), "--exercise", "--output", str(bundle)]
    )
    data = json.loads((bundle / "result.json").read_text())
    return invocation, data, bundle, marker


def test_valid_output_and_filesystem_contract(tmp_path: Path):
    invocation, data, _, marker = run(tmp_path, "valid")
    assert invocation.exit_code == 0, invocation.output
    assert marker.exists()
    assert data["checks"][0]["check_id"].startswith("B001:")
    assert data["checks"][0]["outcome"] == "pass"
    output = next(check for check in data["checks"] if check["check_id"].startswith("SC002"))
    assert output["outcome"] == "pass"


@pytest.mark.parametrize("mode", ["wrong_output", "missing_output"])
def test_invalid_output_fails_independently_and_replays(tmp_path: Path, mode: str):
    invocation, data, bundle, marker = run(tmp_path, mode)
    assert invocation.exit_code == 1, invocation.output
    assert marker.exists()
    assert data["checks"][0]["outcome"] == "pass"
    output = next(check for check in data["checks"] if check["check_id"].startswith("SC002"))
    assert output["outcome"] == "fail"
    assert output["rule_basis"] == "protocol_requirement"
    assert "expected" in output["evidence"] and "observed" in output["evidence"]
    assert data["findings"]
    replay = CliRunner().invoke(
        app, ["replay", str(bundle), "--trust-target", "--output", str(tmp_path / "replay")]
    )
    assert replay.exit_code == 1, replay.output


def test_invalid_profile_input_blocks_before_call(tmp_path: Path):
    invocation, data, _, marker = run(tmp_path, "valid", invalid=True)
    assert invocation.exit_code == 2, invocation.output
    assert not marker.exists()
    assert data["checks"][0]["check_id"].startswith("B001:")
    assert data["checks"][0]["outcome"] == "blocked"
    assert data["usage"]["rpc_calls"] == 2
