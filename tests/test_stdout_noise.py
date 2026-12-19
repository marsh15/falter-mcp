import asyncio
import json
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from falter.cli import app
from falter.errors import TargetError
from falter.models import TargetConfig
from falter.reevaluate import reevaluate
from falter.transport import NativeSession

FIXTURE = Path(__file__).parent / "fixtures" / "transport_target.py"


def target(mode: str, **budgets: int) -> TargetConfig:
    return TargetConfig.model_validate(
        {
            "schema_version": "1",
            "id": "noise",
            "command": [sys.executable, str(FIXTURE), mode],
            "maintainer_owned": True,
            "protocol_revision": "2025-11-25",
            "transport": "stdio",
            "execution": "native",
            "identity": "noise-test",
            "budgets": {"schema_seconds": 5, "startup_seconds": 10, **budgets},
        }
    )


def inspect(tmp_path: Path, mode: str):
    config = tmp_path / "target.json"
    config.write_text(target(mode).model_dump_json())
    bundle = tmp_path / "bundle"
    outcome = CliRunner().invoke(app, ["run", str(config), "--output", str(bundle)])
    return outcome, bundle


async def ask_for_tools(mode: str, tolerate: bool, **budgets: int) -> NativeSession:
    config = target(mode, **budgets)
    async with NativeSession(config, Path("."), tolerate_stdout_noise=tolerate) as session:
        await session.initialize()
        await session.list_tools()
    return session


def test_a_banner_is_recorded_and_the_session_carries_on(tmp_path):
    session = asyncio.run(ask_for_tools("banner", True))
    assert session.stdout_noise == ["Example server listening on stdio"]


def test_noise_is_still_fatal_unless_the_caller_tolerates_it():
    with pytest.raises(TargetError):
        asyncio.run(ask_for_tools("banner", False))


def test_a_broken_frame_still_stops_the_session():
    with pytest.raises(TargetError):
        asyncio.run(ask_for_tools("garbled", True))


def test_a_line_over_the_message_budget_still_stops_the_session():
    with pytest.raises(TargetError):
        asyncio.run(ask_for_tools("oversize", True, message_bytes=1024))


def test_the_run_reports_a_banner_as_a_spec_violation_and_keeps_checking(tmp_path):
    outcome, bundle = inspect(tmp_path, "banner")
    result = json.loads((bundle / "result.json").read_text())
    by_id = {check["check_id"]: check for check in result["checks"]}
    assert outcome.exit_code == 1, outcome.output
    assert by_id["P006"]["outcome"] == "fail"
    assert by_id["P006"]["evidence"]["observed"] == ["Example server listening on stdio"]
    assert by_id["P001/P002"]["outcome"] == "pass"
    assert "P006" in result["check_scope"]
    assert [f["check_id"] for f in result["findings"]] == ["P006"]


def test_a_clean_server_gets_no_noise_check(tmp_path):
    outcome, bundle = inspect(tmp_path, "normal")
    result = json.loads((bundle / "result.json").read_text())
    assert not any(check["check_id"].startswith("P006") for check in result["checks"])
    assert "P006" not in result["check_scope"]


def test_the_noise_verdict_is_reproduced_from_the_stored_trace(tmp_path):
    _, bundle = inspect(tmp_path, "banner")
    again = asyncio.run(reevaluate(bundle))
    assert again["identical"], again["differences"]
