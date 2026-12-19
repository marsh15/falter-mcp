"""Finalize accepted HTTP work before using its records as an independent oracle."""

import asyncio
import sys
import threading
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import pytest

from falter.http_fixture import ControlledHttpFixture
from falter.models import Budgets, Profile, Scenario, TargetConfig
from falter.runner import run
from falter.transport import NativeSession

ROOT = Path(__file__).resolve().parents[1]


def config(script):
    return TargetConfig(
        schema_version="1",
        id="demo",
        command=[sys.executable, str(script), "fixed"],
        maintainer_owned=True,
        protocol_revision="2025-11-25",
        transport="stdio",
        execution="native",
        identity="falter-demo-v2",
        budgets=Budgets(schema_seconds=5),
    )


@pytest.mark.parametrize("complete_before_deadline", [False, True])
def test_inflight_request_is_finalized_before_absence_verdict(
    tmp_path, monkeypatch, complete_before_deadline
):
    body_read = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    original_setup = BaseHTTPRequestHandler.setup
    original_handle = BaseHTTPRequestHandler.handle_one_request
    original_observe = ControlledHttpFixture.observe
    original_finish = ControlledHttpFixture.finish

    class Reader:
        def __init__(self, inner):
            self.inner = inner

        def __getattr__(self, name):
            return getattr(self.inner, name)

        def read(self, length):
            value = self.inner.read(length)
            assert value == b"known body"
            body_read.set()
            assert release.wait(3)
            return value

    def setup(self):
        original_setup(self)
        self.rfile = Reader(self.rfile)

    def handle(self):
        try:
            return original_handle(self)
        finally:
            finished.set()

    class Session(NativeSession):
        async def call_tool(self, *args, **kwargs):
            result = await super().call_tool(*args, **kwargs)
            assert await asyncio.to_thread(body_read.wait, 3)
            return result

    def finish(self, timeout=2.1):
        if complete_before_deadline:
            release.set()
        try:
            return original_finish(
                self, timeout if complete_before_deadline else min(timeout, 0.03)
            )
        finally:
            release.set()

    def observe(self):
        # Removing finalization would use this stale empty snapshot even though
        # the full supported request becomes visible before observe returns.
        snapshot = original_observe(self)
        release.set()
        assert finished.wait(3)
        assert original_observe(self) == [
            {"method": "POST", "path": "/items", "body": "known body"}
        ]
        return snapshot

    monkeypatch.setattr(BaseHTTPRequestHandler, "setup", setup)
    monkeypatch.setattr(BaseHTTPRequestHandler, "handle_one_request", handle)
    monkeypatch.setattr(ControlledHttpFixture, "observe", observe)
    monkeypatch.setattr(ControlledHttpFixture, "finish", finish)
    monkeypatch.setattr("falter.executor.NativeSession", Session)
    script = tmp_path / "writer.py"
    source = (ROOT / "examples/file_writer.py").read_text()
    operation = """import http.client
        from urllib.parse import urlsplit
        origin=urlsplit(args["content"])
        connection=http.client.HTTPConnection(origin.hostname,origin.port,timeout=2)
        connection.request("POST","/items",body="known body")
        """
    script.write_text(source.replace('name = args["path"]', operation + 'name = args["path"]'))
    profile = Profile(
        schema_version="1",
        id="http",
        version="1",
        target_identity="falter-demo-v2",
        tool_allowlist=["write_file"],
        http_fixture={"routes": [{"method": "POST", "path": "/items", "body": "ok"}]},
        scenarios=[
            Scenario(
                id="request",
                tool="write_file",
                arguments={"path": "note.txt", "content": "${fixture_http}"},
                expected_requests=[],
            )
        ],
    )
    try:
        result = asyncio.run(run(config(script), profile, tmp_path / "run"))
    finally:
        release.set()
    assert body_read.is_set()
    assert finished.wait(3)
    assert result["exit_code"] == (1 if complete_before_deadline else 2)
    check = result["checks"][0]
    if complete_before_deadline:
        assert check["outcome"] == "fail"
        assert check["evidence"]["observed"]["requests"] == [
            {"method": "POST", "path": "/items", "body": "known body"}
        ]
        assert result["findings"][0]["check_id"] == "B001:request"
    else:
        assert check["outcome"] == "inconclusive"
        assert "observation deadline" in check["message"]
        assert result["findings"] == []
