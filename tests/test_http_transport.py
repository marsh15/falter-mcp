import asyncio
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from falter.http_transport import HttpSession
from falter.models import TargetConfig
from falter.protocol import BudgetExceeded, TargetError


@pytest.fixture
def endpoint():
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path != "/listening":
                self.send_response(405)
                self.end_headers()
                return
            # The stream a server may offer for its own messages, broken off early.
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", "500")
            self.end_headers()
            self.wfile.write(b": hello\n\n")
            self.close_connection = True

        def do_POST(self):
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path == "/redirect":
                self.send_response(302)
                self.send_header("Location", "/mcp")
                self.end_headers()
                return
            if self.path == "/delay":
                time.sleep(2)
                return
            if self.path == "/compressed":
                self.send_response(200)
                self.send_header("Content-Encoding", "gzip")
                self.end_headers()
                return
            if self.path == "/missing":
                self.send_response(404)
                self.end_headers()
                return
            if self.path == "/malformed":
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b"not json")
                return
            if self.path == "/sse_heartbeats":
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                self.wfile.write(b": heartbeat\n\n" * 1000)
                return
            if self.path == "/oversized_sse":
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                self.wfile.write(b"data: " + b"x" * 4096 + b"\n\n")
                return
            if self.path in {"/secret_json", "/secret_sse"}:
                body = json.dumps(
                    {"jsonrpc": "2.0", "id": data["id"], "error": self.headers["Authorization"]}
                )
                sse = self.path == "/secret_sse"
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream" if sse else "application/json")
                self.end_headers()
                self.wfile.write((f"data: {body}\n\n" if sse else body).encode())
                return
            if self.path == "/truncated":
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", "500")
                self.end_headers()
                self.wfile.write(b'{"jsonrpc"')
                return
            if self.path == "/oversized":
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b"x" * 4096)
                return
            requests.append((data, dict(self.headers)))
            method = data["method"]
            if method == "tools/call" and self.path in {"/rpc_error", "/wrong_id"}:
                response_id = data["id"] if self.path == "/rpc_error" else 999
                body = json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": response_id,
                        "error": {"code": -32602, "message": "invalid request"},
                    }
                ).encode()
                self.send_response(400)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)
                return
            if "id" not in data:
                self.send_response(202)
                self.end_headers()
                return
            if method == "server/discover":
                result = {
                    "supportedVersions": ["2026-07-28"],
                    "capabilities": {"tools": {}},
                    "resultType": "complete",
                    "_meta": {
                        "io.modelcontextprotocol/serverInfo": {"name": "modern", "version": "1"}
                    },
                }
            elif method == "initialize":
                result = {
                    "protocolVersion": "2025-11-25",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "test", "version": "1"},
                }
            elif method == "tools/list":
                result = {"tools": [{"name": "echo", "inputSchema": {"type": "object"}}]}
                if self.headers.get("mcp-protocol-version") == "2026-07-28":
                    result.update({"cacheScope": "private", "ttlMs": 0, "resultType": "complete"})
            else:
                result = {"content": [{"type": "text", "text": "ok"}]}
            if self.headers.get("Authorization"):
                result["echoedSecret"] = self.headers["Authorization"]
            body = json.dumps({"jsonrpc": "2.0", "id": data["id"], "result": result}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/mcp", requests
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def test_http_lifecycle(endpoint, monkeypatch):
    asyncio.run(_http_lifecycle(endpoint, monkeypatch))


async def _http_lifecycle(endpoint, monkeypatch):
    url, requests = endpoint
    monkeypatch.setenv("FALTER_HTTP_TOKEN", "secret-token")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("NO_PROXY", "")
    target = TargetConfig.model_validate(
        {
            "schema_version": "1",
            "id": "http",
            "maintainer_owned": True,
            "protocol_revision": "2025-11-25",
            "transport": "streamable_http",
            "execution": "endpoint",
            "identity": "http-v1",
            "url": url,
            "headers": {"Authorization": "FALTER_HTTP_TOKEN"},
        }
    )
    async with HttpSession(target) as session:
        await session.initialize()
        assert (await session.list_tools())[0]["name"] == "echo"
        assert (await session.call_tool("echo", {}))["content"][0]["text"] == "ok"
        assert session.rpc_calls == 3
        assert session.evidence["http_bytes"] > 0
        assert "secret-token" not in str(session.evidence)
        assert "[REDACTED]" in str(session.evidence)
    assert all(headers.get("Authorization") == "secret-token" for _, headers in requests)
    assert any(data["method"] == "notifications/initialized" for data, _ in requests)


@pytest.mark.parametrize(
    "path,error",
    [
        ("redirect", TargetError),
        ("oversized", BudgetExceeded),
        ("missing", TargetError),
        ("compressed", TargetError),
        ("delay", BudgetExceeded),
        ("malformed", TargetError),
        ("truncated", TargetError),
        ("sse_heartbeats", BudgetExceeded),
        ("oversized_sse", TargetError),
    ],
)
def test_http_rejects_redirect_and_oversized_body(endpoint, path, error):
    url, _ = endpoint
    target = TargetConfig.model_validate(
        {
            "schema_version": "1",
            "id": "http",
            "maintainer_owned": True,
            "protocol_revision": "2025-11-25",
            "transport": "streamable_http",
            "execution": "endpoint",
            "identity": "http-v1",
            "url": url.rsplit("/", 1)[0] + "/" + path,
            "budgets": {"message_bytes": 1024, "capture_bytes": 2048, "startup_seconds": 0.2},
        }
    )

    async def execute():
        async with HttpSession(target) as session:
            with pytest.raises(error):
                await session.initialize()

    asyncio.run(execute())


def test_modern_http_discovery(endpoint):
    url, requests = endpoint
    target = TargetConfig.model_validate(
        {
            "schema_version": "1",
            "id": "http",
            "maintainer_owned": True,
            "protocol_revision": "2026-07-28",
            "transport": "streamable_http",
            "execution": "endpoint",
            "identity": "http-v1",
            "url": url,
        }
    )

    async def execute():
        async with HttpSession(target) as session:
            info = await session.initialize()
            assert info["protocolVersion"] == "2026-07-28"
            assert (await session.list_tools())[0]["name"] == "echo"

    asyncio.run(execute())
    assert requests[0][0]["method"] == "server/discover"
    assert all(
        next((v for k, v in headers.items() if k.lower() == "mcp-protocol-version"), None)
        == "2026-07-28"
        for _, headers in requests
    )


@pytest.mark.parametrize("mode", ["rpc_error", "wrong_id"])
def test_only_matching_wire_error_is_normalized(endpoint, mode):
    url, _ = endpoint
    target = TargetConfig.model_validate(
        {
            "schema_version": "1",
            "id": "http",
            "maintainer_owned": True,
            "protocol_revision": "2025-11-25",
            "transport": "streamable_http",
            "execution": "endpoint",
            "identity": "http-v1",
            "url": url.rsplit("/", 1)[0] + "/" + mode,
            "budgets": {"call_seconds": 0.5},
        }
    )

    async def execute():
        async with HttpSession(target) as session:
            await session.initialize()
            if mode == "rpc_error":
                response = await session.call_tool("echo", {})
                assert response["isError"] is True
                assert response["falter_rpc_error"]["code"] == -32602
            else:
                with pytest.raises(TargetError):
                    await session.call_tool("echo", {})
            assert "invalid request" in str(session.evidence)

    asyncio.run(execute())


def test_http_requests_stay_on_configured_endpoint():
    import httpx2

    from falter.http_transport import _BoundedTransport

    async def run():
        config = TargetConfig.model_validate(
            {
                "schema_version": "1",
                "id": "http",
                "maintainer_owned": True,
                "protocol_revision": "2025-11-25",
                "transport": "streamable_http",
                "execution": "endpoint",
                "identity": "x",
                "url": "https://example.com/mcp",
            }
        )
        session = HttpSession(config)
        session._failure = asyncio.get_running_loop().create_future()
        transport = _BoundedTransport(session)
        try:
            request = httpx2.Request("POST", "https://example.com/other", content=b"{}")
            response = await transport.handle_async_request(request)
            assert response.status_code == 403
            assert isinstance(session._failure.result(), TargetError)
        finally:
            await transport.aclose()

    asyncio.run(run())


def test_shutdown_ignores_closed_channel_but_preserves_other_errors(monkeypatch):
    from anyio import ClosedResourceError

    target = TargetConfig(
        schema_version="1",
        id="shutdown",
        maintainer_owned=True,
        protocol_revision="2025-11-25",
        transport="streamable_http",
        execution="endpoint",
        identity="shutdown",
        url="http://127.0.0.1/mcp",
    )
    session = HttpSession(target)

    async def closed():
        raise ExceptionGroup("shutdown", [ClosedResourceError()])

    monkeypatch.setattr(session._stack, "aclose", closed)
    asyncio.run(session.__aexit__(None, None, None))

    async def unexpected():
        raise ExceptionGroup("shutdown", [ClosedResourceError(), RuntimeError("unexpected")])

    monkeypatch.setattr(session._stack, "aclose", unexpected)
    with pytest.raises(ExceptionGroup):
        asyncio.run(session.__aexit__(None, None, None))


def test_a_dropped_listening_stream_does_not_end_the_session(endpoint):
    url, _ = endpoint
    target = TargetConfig.model_validate(
        {
            "schema_version": "1",
            "id": "http",
            "maintainer_owned": True,
            "protocol_revision": "2025-11-25",
            "transport": "streamable_http",
            "execution": "endpoint",
            "identity": "http-v1",
            "url": url.rsplit("/", 1)[0] + "/listening",
        }
    )

    async def execute():
        async with HttpSession(target) as session:
            await session.initialize()
            for _ in range(4):
                await asyncio.sleep(0.2)
                assert (await session.call_tool("echo", {}))["content"][0]["text"] == "ok"

    asyncio.run(execute())


@pytest.mark.parametrize("path", ["secret_json", "secret_sse"])
def test_a_reply_the_sdk_cannot_parse_is_not_quoted_with_its_secret(endpoint, monkeypatch, path):
    url, _ = endpoint
    secret = "sk-live-ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-abcdefghijklmnopqrstuvwxyz"
    monkeypatch.setenv("FALTER_HTTP_TOKEN", secret)
    target = TargetConfig.model_validate(
        {
            "schema_version": "1",
            "id": "http",
            "maintainer_owned": True,
            "protocol_revision": "2025-11-25",
            "transport": "streamable_http",
            "execution": "endpoint",
            "identity": "http-v1",
            "url": url.rsplit("/", 1)[0] + "/" + path,
            "headers": {"Authorization": "FALTER_HTTP_TOKEN"},
            "budgets": {"startup_seconds": 5},
        }
    )

    async def execute():
        async with HttpSession(target) as session:
            with pytest.raises(TargetError) as caught:
                await session.initialize()
            return str(caught.value) + str(session.evidence)

    text = asyncio.run(execute())
    assert secret[:12] not in text and secret[-12:] not in text


def test_a_body_cut_inside_a_character_keeps_no_part_of_a_secret():
    secret = "https://user:p\u00e4ssword-tail@host/"
    target = TargetConfig.model_construct(headers={})
    session = HttpSession(target)
    session._secrets = [secret]
    body = f"data: {secret}".encode()
    for end in range(body.index(b"\xc3"), body.index(b"\xc3") + 3):
        session._responses = [{"status": 200, "body": bytearray(body[:end])}]
        assert session.evidence["responses"][0]["body"] == "data: [REDACTED]"
