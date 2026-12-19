import asyncio
import json
import sys
from pathlib import Path

import pytest

from falter.models import Budgets, Profile, Scenario, TargetConfig
from falter.runner import run
from falter.sensitive_checks import check_sensitive_policy

SCRIPT = Path(__file__).parent / "fixtures" / "negative_target.py"
SOURCE = "FALTER_NEGATIVE_SECRET"
SECRET = 'sëcret\n"value'


def target(mode: str) -> TargetConfig:
    return TargetConfig(
        schema_version="1",
        id="target",
        command=[sys.executable, str(SCRIPT), mode],
        maintainer_owned=True,
        protocol_revision="2025-11-25",
        transport="stdio",
        execution="native",
        identity="target",
        env={"VALUE": SOURCE},
        budgets=Budgets(schema_seconds=5),
    )


def profile(
    *,
    invalid: bool = False,
    value: object = "ok",
    output: bool = False,
    logs: bool = False,
    sensitive: bool = False,
) -> Profile:
    return Profile(
        schema_version="1",
        id="p",
        version="1",
        target_identity="target",
        tool_allowlist=["write"],
        sensitive_sources=[SOURCE] if sensitive else [],
        forbid_secret_output=output,
        forbid_secret_logs=logs,
        scenarios=[
            Scenario(
                id="s",
                tool="write",
                arguments={"value": value},
                expected_files={"forbidden.txt": None},
                argument_mode="invalid" if invalid else "valid",
            )
        ],
    )


@pytest.fixture(autouse=True)
def set_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(SOURCE, SECRET)


@pytest.mark.parametrize(
    "mode,outcome",
    [
        ("reject-tool", "pass"),
        ("reject-rpc", "pass"),
        ("accept-invalid", "fail"),
        ("effect-before-error", "fail"),
    ],
)
def test_negative_cases(tmp_path: Path, mode: str, outcome: str) -> None:
    result = asyncio.run(run(target(mode), profile(invalid=True, value=123), tmp_path / "bundle"))
    assert next(x for x in result["checks"] if x["check_id"] == "SC003:s")["outcome"] == outcome
    assert result["exit_code"] == (0 if outcome == "pass" else 1)


def test_invalid_mode_valid_arguments_are_blocked_before_call(tmp_path: Path) -> None:
    result = asyncio.run(run(target("accept-invalid"), profile(invalid=True), tmp_path / "bundle"))
    assert result["checks"][0]["outcome"] == "blocked"
    assert result["usage"]["rpc_calls"] == 2
    assert result["exit_code"] == 2


@pytest.mark.parametrize(
    "mode,output,logs,family,expected",
    [
        ("echo-sensitive", True, False, "SA003", "fail"),
        ("log-sensitive", False, True, "OP001", "fail"),
        ("clean", True, True, "SA003", "pass"),
    ],
)
def test_explicit_sensitive_policy(
    tmp_path: Path, mode: str, output: bool, logs: bool, family: str, expected: str
) -> None:
    destination = tmp_path / "bundle"
    selected = profile(
        value="${env:FALTER_NEGATIVE_SECRET}", output=output, logs=logs, sensitive=True
    )
    result = asyncio.run(run(target(mode), selected, destination))
    check = next(x for x in result["checks"] if x["check_id"] == f"{family}:s")
    assert check["outcome"] == expected
    assert check["rule_basis"] == "deployment_policy"
    for path in destination.iterdir():
        text = path.read_text()
        assert SECRET not in text
        assert json.dumps(SECRET, ensure_ascii=True)[1:-1] not in text
    replay = json.loads((destination / "replay.json").read_text())
    assert replay["target"]["env"]["VALUE"] == SOURCE


def test_no_policy_does_not_claim_leak(tmp_path: Path) -> None:
    result = asyncio.run(run(target("echo-sensitive"), profile(), tmp_path / "bundle"))
    assert all(not x["check_id"].startswith(("SA003", "OP001")) for x in result["checks"])


def test_unknown_sensitive_source_rejected_before_start(tmp_path: Path) -> None:
    selected = profile(sensitive=True).model_copy(update={"sensitive_sources": ["UNKNOWN"]})
    with pytest.raises(ValueError, match="explicitly mapped"):
        asyncio.run(run(target("clean"), selected, tmp_path / "bundle"))
    assert not (tmp_path / "bundle").exists()


def test_incomplete_and_endpoint_logs_never_prove_absence() -> None:
    selected = profile(output=True, logs=True, sensitive=True)
    checks = check_sensitive_policy(
        selected, [], scenario="s", completed=False, endpoint=True, required=True
    )
    assert [(c.check_id, c.outcome.value) for c in checks] == [
        ("SA003:s", "inconclusive"),
        ("OP001:s", "unsupported"),
    ]
