import asyncio
import os
import sys
from pathlib import Path

import pytest

from falter.models import Budgets, TargetConfig
from falter.transport import BudgetExceeded, NativeSession, TargetError


def test_concurrent_wire_errors_follow_their_request_ids(tmp_path):
    async def scenario():
        config = target("concurrent_errors").model_copy(update={"env": {}})
        async with NativeSession(config, tmp_path) as session:
            await session.initialize()
            replies = await asyncio.gather(
                session.call_tool("env", {"label": "first"}),
                session.call_tool("env", {"label": "second"}),
            )
            return [reply["falter_rpc_error"]["data"] for reply in replies]

    assert asyncio.run(scenario()) == [{"label": "first"}, {"label": "second"}]


FIXTURE = Path(__file__).parent / "fixtures" / "transport_target.py"


def target(mode: str = "normal", **budgets: object) -> TargetConfig:
    return TargetConfig(
        schema_version="1",
        id="fixture",
        command=[sys.executable, str(FIXTURE), mode],
        maintainer_owned=True,
        protocol_revision="2025-11-25",
        transport="stdio",
        execution="native",
        identity="fixture",
        env={"ONLY": "FALTER_TEST_SECRET"},
        budgets=Budgets(**budgets),
    )


def test_native_roundtrip_and_explicit_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FALTER_TEST_SECRET", "hidden-value")

    async def run() -> None:
        async with NativeSession(target(), tmp_path) as session:
            assert (await session.initialize())["protocolVersion"] == "2025-11-25"
            assert (await session.list_tools())[0]["name"] == "env"
            result = await session.call_tool("env", {})
            # The advertised schema requires a missing field; only the envelope is checked.
            assert result["structuredContent"] == {}
            content = result["content"][0]["text"]
            assert "ONLY" in content and "FALTER_FIXTURE" in content and "HOME" not in content
            assert session.evidence["stdout_bytes"] > 0
            assert "hidden-value" not in str(session.evidence)
            assert "[REDACTED]" in str(session.evidence)
            assert session.secret_events == [{"source": "FALTER_TEST_SECRET", "channel": "stdout"}]

    asyncio.run(run())


@pytest.mark.parametrize(
    "mode,budgets",
    [
        ("hang", {"startup_seconds": 0.1}),
        ("oversize", {"message_bytes": 256}),
        ("flood", {"capture_bytes": 256}),
    ],
)
def test_limits(
    tmp_path: Path, mode: str, budgets: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FALTER_TEST_SECRET", "hidden-value")

    async def run() -> None:
        async with NativeSession(target(mode, **budgets), tmp_path) as session:
            with pytest.raises(BudgetExceeded):
                await session.initialize()

    asyncio.run(run())


@pytest.mark.parametrize("mode", ["malformed", "revision"])
def test_bad_protocol(tmp_path: Path, mode: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FALTER_TEST_SECRET", "hidden-value")

    async def run() -> None:
        async with NativeSession(target(mode), tmp_path) as session:
            with pytest.raises(TargetError):
                await session.initialize()

    asyncio.run(run())


def test_rpc_budget(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FALTER_TEST_SECRET", "hidden-value")

    async def run() -> None:
        async with NativeSession(target(rpc_calls=1), tmp_path) as session:
            await session.initialize()
            with pytest.raises(BudgetExceeded):
                await session.list_tools()

    asyncio.run(run())


@pytest.mark.skipif(not hasattr(os, "fork"), reason="requires POSIX process groups")
def test_process_group_cleanup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FALTER_TEST_SECRET", "hidden-value")

    async def run() -> None:
        async with NativeSession(target("tree"), tmp_path) as session:
            await session.initialize()
        pid = int((tmp_path / "child.pid").read_text())
        for _ in range(100):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return
            await asyncio.sleep(0.01)
        pytest.fail("target descendant survived shutdown")

    asyncio.run(run())


def test_modern_discovery_and_stamps(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FALTER_TEST_SECRET", "hidden-value")

    async def run() -> None:
        config = target("modern").model_copy(update={"protocol_revision": "2026-07-28"})
        async with NativeSession(config, tmp_path) as session:
            info = await session.initialize()
            assert info["protocolVersion"] == "2026-07-28"
            assert info["serverInfo"]["name"] == "modern"
            assert (await session.list_tools())[0]["name"] == "env"
            assert (await session.call_tool("env", {}))["structuredContent"] == {}

    asyncio.run(run())


def test_modern_continuation_is_not_guessed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FALTER_TEST_SECRET", "hidden-value")

    async def run() -> None:
        config = target("modern_input").model_copy(update={"protocol_revision": "2026-07-28"})
        async with NativeSession(config, tmp_path) as session:
            await session.initialize()
            with pytest.raises(TargetError, match="additional input"):
                await session.call_tool("env", {})

    asyncio.run(run())


def test_wire_tool_rejection_is_preserved(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FALTER_TEST_SECRET", "hidden-value")

    async def run() -> None:
        async with NativeSession(target("rpc_error"), tmp_path) as session:
            await session.initialize()
            result = await session.call_tool("env", {})
            assert result["isError"] is True
            assert result["falter_rpc_error"]["code"] == -32602

    asyncio.run(run())


@pytest.mark.parametrize(
    "rounds,provided,success",
    [
        (2, [{"ask": {"roots": []}}, {"ask": {"roots": []}}], True),
        (1, [{"ask": {"roots": []}}, {"ask": {"roots": []}}], False),
        (0, [{"ask": {"roots": []}}], False),
        (2, [{"wrong": {"roots": []}}], False),
        (2, [{"ask": {"action": "accept"}}], False),
    ],
)
def test_explicit_mrtr(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    rounds: int,
    provided: list[dict[str, object]],
    success: bool,
) -> None:
    monkeypatch.setenv("FALTER_TEST_SECRET", "hidden-value")

    async def run() -> None:
        config = target("modern_mrtr2", mrtr_rounds=rounds).model_copy(
            update={"protocol_revision": "2026-07-28"}
        )
        async with NativeSession(config, tmp_path) as session:
            await session.initialize()
            if success:
                result = await session.call_tool("env", {}, provided)
                assert result["resultType"] == "complete"
                assert session.rpc_calls == 4
            else:
                with pytest.raises(TargetError):
                    await session.call_tool("env", {}, provided)

    asyncio.run(run())


def test_single_round_continuation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FALTER_TEST_SECRET", "hidden-value")

    async def run() -> None:
        config = target("modern_mrtr1", mrtr_rounds=1).model_copy(
            update={"protocol_revision": "2026-07-28"}
        )
        async with NativeSession(config, tmp_path) as session:
            await session.initialize()
            result = await session.call_tool("env", {}, [{"ask": {"roots": []}}])
            assert result["resultType"] == "complete"
            assert session.rpc_calls == 3

    asyncio.run(run())


def test_escaped_secret_redacted_from_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FALTER_TEST_SECRET", 'é"token')

    async def run() -> None:
        async with NativeSession(target(), tmp_path) as session:
            await session.initialize()
            await session.call_tool("env", {})
            assert "\\u00e9" not in str(session.evidence)
            assert "[REDACTED]" in str(session.evidence)
            assert session.secret_events == [{"source": "FALTER_TEST_SECRET", "channel": "stdout"}]

    asyncio.run(run())
