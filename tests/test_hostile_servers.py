"""A server that misbehaves must cost its own verdicts, never Falter's exit status or evidence."""

import asyncio
import json
import os
import signal
import sys
import time
from pathlib import Path

import pytest
from typer.testing import CliRunner

from falter.cli import app
from falter.models import TargetConfig
from falter.transport import NativeSession, finish_despite_cancel

SERVER = """
import json, os, signal, sys, time
mode, listing = sys.argv[1], json.loads(sys.argv[2])
if mode == "stubborn":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    open(sys.argv[3], "w").write(str(os.getpid()))
def reply(request, result):
    print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}), flush=True)
for line in sys.stdin:
    request = json.loads(line)
    if "id" not in request:
        continue
    if request["method"] == "initialize":
        reply(request, {"protocolVersion": "2025-11-25", "capabilities": {"tools": {}},
                        "serverInfo": {"name": "hostile", "version": "1"}})
    elif request["method"] == "tools/list":
        if mode == "blank-lines":
            sys.stdout.write("\\n" * 400_000)
        cursor = (request.get("params") or {}).get("cursor")
        page = listing[int(cursor or 0)]
        following = int(cursor or 0) + 1
        more = {"nextCursor": str(following)} if following < len(listing) else {}
        reply(request, {"tools": page, **more})
    elif request["method"] == "tools/call" and mode == "silent-call":
        continue
    elif request["method"] == "tools/call":
        reply(request, {"content": [{"type": "text", "text": "ok"}]})
    else:
        print(json.dumps({"jsonrpc": "2.0", "id": request["id"],
                          "error": {"code": -32601, "message": "no"}}), flush=True)
if mode == "stubborn":
    time.sleep(60)
"""
GOOD = {"name": "good", "inputSchema": {"type": "object"}}


def config(tmp_path: Path, pages: list, mode: str = "plain", **budgets) -> dict:
    server = tmp_path / "server.py"
    server.write_text(SERVER)
    return {
        "schema_version": "1",
        "id": "hostile",
        "command": [sys.executable, str(server), mode, json.dumps(pages), str(tmp_path / "pid")],
        "maintainer_owned": True,
        "protocol_revision": "2025-11-25",
        "transport": "stdio",
        "execution": "native",
        "identity": "hostile@1",
        "budgets": {"schema_seconds": 10, **budgets},
    }


@pytest.mark.parametrize(
    "schema",
    [
        {"type": "object", "properties": {"a": {"type": "string", "format": ["uri"]}}},
        {"type": "object", "default": {}, "required": 5},
        {"type": "object", "default": {}, "properties": ["a"]},
        {"type": "object", "properties": {"a": {"type": [{}]}}, "required": ["a"]},
    ],
)
def test_planning_survives_a_malformed_schema(schema):
    from falter.auto import _probe_tool
    from falter.probes.ssrf import url_parameter
    from falter.sandbox.recipe import ScanSetup

    schema = {**schema, "required": schema.get("required", ["a"])}
    tool = {"name": "bad", "inputSchema": schema}
    assert url_parameter(tool) is None
    target = TargetConfig.model_validate(config(Path("/unused").parent / "tmp", [[]]))
    trace, *_ = asyncio.run(
        _probe_tool(
            target, tool, ScanSetup(schema_version="1"), {}, time.monotonic() + 60, None, None
        )
    )
    assert trace.note and not any(probe.sent for probe in trace.probes)


def test_one_malformed_schema_does_not_end_the_scan(tmp_path: Path):
    bad = {"name": "bad", "inputSchema": {"type": "object", "default": {}, "required": 5}}
    target = tmp_path / "target.json"
    target.write_text(json.dumps(config(tmp_path, [[bad, GOOD]])))
    outcome = CliRunner().invoke(
        app, ["auto", str(target), "--allow-native-auto", "--output", str(tmp_path / "run")]
    )
    result = json.loads((tmp_path / "run" / "result.json").read_text())
    assert outcome.exit_code == result["exit_code"] == 1, outcome.output
    assert [f["check_id"] for f in result["findings"]] == ["SC001:bad:inputSchema"]
    assert result["coverage"]["tools"]["good"]["succeeded"] is True
    assert "malformed" in result["coverage"]["tools"]["bad"]["note"]


def test_a_nameless_tool_is_inconclusive_and_the_bundle_is_still_written(tmp_path: Path):
    target = tmp_path / "target.json"
    target.write_text(json.dumps(config(tmp_path, [[{"inputSchema": {"type": "object"}}]])))
    outcome = CliRunner().invoke(
        app, ["auto", str(target), "--allow-native-auto", "--output", str(tmp_path / "run")]
    )
    assert outcome.exit_code == 2, outcome.output
    result = json.loads((tmp_path / "run" / "result.json").read_text())
    assert result["checks"][0]["outcome"] == "inconclusive"


def test_a_refused_listing_keeps_the_pages_before_it(tmp_path: Path):
    # The SDK accepts the first page and refuses the second, whose tool has no input schema.
    target = TargetConfig.model_validate(config(tmp_path, [[GOOD], [{"name": "loose"}]]))

    async def listed():
        async with NativeSession(target, tmp_path, tolerate_stdout_noise=True) as session:
            await session.initialize()
            tools = await session.list_tools()
            return [tool["name"] for tool in tools], session.listing_refused

    names, refused = asyncio.run(listed())
    assert names == ["good", "loose"] and refused


def test_a_flood_of_blank_lines_does_not_stall_the_event_loop(tmp_path: Path):
    target = TargetConfig.model_validate(config(tmp_path, [[GOOD]], "blank-lines"))
    gaps = []

    async def heartbeat():
        last = time.monotonic()
        while True:
            await asyncio.sleep(0.01)
            gaps.append(time.monotonic() - last)
            last = time.monotonic()

    async def listed():
        beat = asyncio.create_task(heartbeat())
        async with NativeSession(target, tmp_path, tolerate_stdout_noise=True) as session:
            await session.initialize()
            tools = await session.list_tools()
        beat.cancel()
        return tools

    assert len(asyncio.run(listed())) == 1
    # Copying the rest of the buffer for every line took seconds per 64 KiB read.
    assert max(gaps) < 2


def test_a_deadline_during_cleanup_still_kills_the_server(tmp_path: Path):
    target = TargetConfig.model_validate(config(tmp_path, [[GOOD]], "stubborn", shutdown_seconds=3))

    async def interrupted():
        async with NativeSession(target, tmp_path) as session:
            await session.initialize()
            session._closing = True
            async with asyncio.timeout(0.5):
                await session._cleanup()

    with pytest.raises(TimeoutError):
        asyncio.run(interrupted())
    pid = int((tmp_path / "pid").read_text())
    try:
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)
    finally:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def test_cleanup_finishes_before_a_cancellation_is_delivered():
    finished = []

    async def cleanup():
        await asyncio.sleep(0.1)
        finished.append(True)
        return "done"

    async def cancelled():
        async with asyncio.timeout(0.01):
            await finish_despite_cancel(cleanup())

    with pytest.raises(TimeoutError):
        asyncio.run(cancelled())
    assert finished == [True]
    assert asyncio.run(finish_despite_cancel(cleanup())) == "done"


def test_stderr_characters_split_across_reads_are_decoded(tmp_path: Path):
    target = TargetConfig.model_validate(config(tmp_path, [[GOOD]]))
    session = NativeSession(target, tmp_path)
    data = "pässword".encode()
    session._capture("stderr", data[:2])
    session._capture("stderr", data[2:])
    assert session._evidence["stderr"] == "pässword"


@pytest.mark.parametrize("observation", [False, True])
def test_a_reply_that_arrives_with_the_end_of_the_stream_is_kept(tmp_path: Path, observation):
    from falter.transport import TargetError

    target = TargetConfig.model_validate(config(tmp_path, [[GOOD]]))

    async def both():
        session = NativeSession(target, tmp_path)
        session._failure = asyncio.get_running_loop().create_future()

        async def answer():
            session._fail(TargetError("target stdout closed"), observation=observation)
            return "reply"

        return await session._request(answer(), 5)

    if observation:
        # Lost or over-budget capture still outranks the reply: the evidence is incomplete.
        with pytest.raises(TargetError, match="stdout closed"):
            asyncio.run(both())
    else:
        assert asyncio.run(both()) == "reply"


def test_a_harness_defect_in_one_session_is_reported_as_one(tmp_path: Path, monkeypatch):
    import falter.auto as auto

    def broken(*args):
        raise RuntimeError("bug")

    monkeypatch.setattr(auto, "listing_hash", broken)
    monkeypatch.setattr(auto, "listing_stability", lambda *args: None)
    target = tmp_path / "target.json"
    target.write_text(json.dumps(config(tmp_path, [[]])))
    trace = auto.ToolTrace("good", GOOD, [auto.ProbeRecord("valid", "r", {}, "established")])
    from falter.auto_checks import liveness_check
    from falter.models import Outcome
    from falter.sandbox.recipe import ScanSetup

    trace.note, *_ = asyncio.run(
        auto._run_session(
            TargetConfig.model_validate(config(tmp_path, [[GOOD]])),
            trace,
            ScanSetup(schema_version="1"),
            time.monotonic() + 60,
        )
    )
    check = liveness_check(trace)
    assert check and check.outcome == Outcome.HARNESS_ERROR and "bug" in check.message


def test_a_call_that_stops_the_case_is_still_in_the_trace(tmp_path: Path):
    from falter.executor import execute_case
    from falter.models import Profile

    silent = config(tmp_path, [[GOOD]], "silent-call", call_seconds=1)
    profile = Profile.model_validate(
        {
            "schema_version": "1",
            "id": "p",
            "version": "1",
            "target_identity": "hostile@1",
            "tool_allowlist": ["good"],
            "scenarios": [{"id": "s", "tool": "good", "arguments": {"a": 1}, "output_only": True}],
        }
    )
    target = TargetConfig.model_validate(silent)
    case = asyncio.run(
        execute_case(target, profile, profile.scenarios[0], {}, time.monotonic() + 60, 0, 0)
    )
    assert [call["arguments"] for call in case.trace.calls] == [{"a": 1}]
    assert case.trace.responses == []


def test_the_scan_scope_names_every_check_family_that_reported(tmp_path: Path):
    target = tmp_path / "target.json"
    target.write_text(json.dumps(config(tmp_path, [[GOOD]])))
    CliRunner().invoke(
        app, ["auto", str(target), "--allow-native-auto", "--output", str(tmp_path / "run")]
    )
    result = json.loads((tmp_path / "run" / "result.json").read_text())
    families = {check["check_id"].split(":")[0] for check in result["checks"]}
    assert "OP003" in families and families <= set(result["check_scope"])
