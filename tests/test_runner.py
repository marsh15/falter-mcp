import asyncio
import json
import sys
from pathlib import Path

import pytest

from falter.models import Budgets, Profile, Scenario, TargetConfig
from falter.runner import run

SCRIPT = """
import json, os, sys, time
mode = sys.argv[1]
for line in sys.stdin:
    request = json.loads(line)
    if 'id' not in request:
        continue
    method = request['method']
    if mode == 'hang':
        time.sleep(10)
    if method == 'initialize':
        result = {'protocolVersion': '2025-11-25', 'capabilities': {'tools': {}},
                  'serverInfo': {'name': os.environ.get('VALUE', 'test'), 'version': '1'}}
    elif method == 'tools/list':
        result = {'tools': [{'name': 'test', 'inputSchema': {'type': 'object'}}]}
    else:
        result = {'content': [{'type': 'text', 'text': os.environ.get('VALUE', '')}],
                  'isError': mode == 'error'}
    print(json.dumps({'jsonrpc': '2.0', 'id': request['id'], 'result': result}), flush=True)
"""


def make_target(tmp_path: Path, mode: str = "normal", **budgets: object) -> TargetConfig:
    script = tmp_path / "target.py"
    script.write_text(SCRIPT)
    return TargetConfig(
        schema_version="1",
        id="test",
        command=[sys.executable, str(script), mode],
        maintainer_owned=True,
        protocol_revision="2025-11-25",
        transport="stdio",
        execution="native",
        identity="test",
        env={"VALUE": "FALTER_TEST_RUNNER_SECRET"},
        budgets=Budgets(**{"schema_seconds": 5, **budgets}),
    )


def make_profile(count: int = 1, required: bool = True) -> Profile:
    return Profile(
        schema_version="1",
        id="profile",
        version="1",
        target_identity="test",
        tool_allowlist=["test"],
        seed_files={"state.txt": "expected"},
        scenarios=[
            Scenario(
                id=f"case{i}",
                tool="test",
                arguments={},
                expected_files={"state.txt": "expected"},
                required=required,
            )
            for i in range(count)
        ],
    )


@pytest.fixture(autouse=True)
def secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FALTER_TEST_RUNNER_SECRET", "private-runner-value")


def test_rpc_budget_is_shared_across_scenarios(tmp_path: Path) -> None:
    result = asyncio.run(run(make_target(tmp_path, rpc_calls=3), make_profile(2), tmp_path / "out"))
    behavioral = [check for check in result["checks"] if check["check_id"].startswith("B001:")]
    assert [check["outcome"] for check in behavioral] == ["pass", "inconclusive"]
    output = next(check for check in result["checks"] if check["check_id"].startswith("SC002:"))
    assert output["outcome"] == "not_applicable"
    assert output["required"] is False
    assert result["usage"]["rpc_calls"] == 3
    assert result["exit_code"] == 2


def test_scan_timeout_writes_incomplete_bundle(tmp_path: Path) -> None:
    output = tmp_path / "out"
    result = asyncio.run(
        run(make_target(tmp_path, "hang", scan_seconds=0.2), make_profile(), output)
    )
    assert result["checks"][0]["outcome"] == "inconclusive"
    assert result["exit_code"] == 2
    assert json.loads((output / "result.json").read_text())["exit_code"] == 2


def test_error_response_fails_even_when_seed_matches(tmp_path: Path) -> None:
    result = asyncio.run(run(make_target(tmp_path, "error"), make_profile(), tmp_path / "out"))
    assert result["checks"][0]["outcome"] == "fail"
    assert result["exit_code"] == 1


def test_secret_redacted_from_results_and_bundle(tmp_path: Path) -> None:
    output = tmp_path / "out"
    result = asyncio.run(run(make_target(tmp_path), make_profile(), output))
    assert "private-runner-value" not in json.dumps(result)
    assert "[REDACTED]" in json.dumps(result)
    for path in output.iterdir():
        assert "private-runner-value" not in path.read_text()


def test_optional_harness_error_still_incomplete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*args: object, **kwargs: object) -> object:
        raise RuntimeError("harness failure")

    monkeypatch.setattr("falter.executor.FileFixture", broken)
    result = asyncio.run(run(make_target(tmp_path), make_profile(required=False), tmp_path / "out"))
    assert result["checks"][0]["outcome"] == "harness_error"
    assert result["exit_code"] == 2


def test_startup_failure_preserves_bounded_diagnostics(tmp_path: Path) -> None:
    target = make_target(tmp_path)
    Path(target.command[1]).write_text(
        "import sys; sys.stderr.write('startup diagnostic'); sys.exit(1)"
    )
    result = asyncio.run(run(target, make_profile(), tmp_path / "out"))
    assert result["exit_code"] == 2
    assert result["evidence"][0]["stderr"] == "startup diagnostic"


def test_optional_scenario_keeps_all_its_checks_nonblocking(tmp_path: Path) -> None:
    result = asyncio.run(
        run(make_target(tmp_path, "error"), make_profile(required=False), tmp_path / "out")
    )
    assert result["exit_code"] == 0
    assert all(check["required"] is False for check in result["checks"])
    assert [check["outcome"] for check in result["checks"]] == ["fail", "not_applicable"]
