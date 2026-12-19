import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from typer.testing import CliRunner

from falter.cli import app


@pytest.fixture
def endpoint(monkeypatch):
    requests = []
    monkeypatch.setenv("FALTER_TEST_HTTP_TOKEN", "private-http-token")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.send_response(405)
            self.end_headers()

        def do_POST(self):
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append((data, dict(self.headers)))
            if "id" not in data:
                self.send_response(202)
                self.end_headers()
                return
            method = data["method"]
            if method == "initialize":
                result = {
                    "protocolVersion": "2025-11-25",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "test", "version": "1"},
                }
            elif method == "server/discover":
                result = {
                    "supportedVersions": ["2026-07-28"],
                    "capabilities": {"tools": {}},
                    "resultType": "complete",
                    "_meta": {
                        "io.modelcontextprotocol/serverInfo": {"name": "test", "version": "1"}
                    },
                }
            elif method == "tools/list":
                result = {
                    "tools": [
                        {
                            "name": "write",
                            "inputSchema": {"type": "object"},
                            "outputSchema": {
                                "type": "object",
                                "properties": {"written": {"type": "boolean"}},
                                "required": ["written"],
                            },
                        },
                        {
                            "name": "list_records",
                            "inputSchema": {
                                "type": "object",
                                "properties": {
                                    "root": {"type": "string"},
                                    "limit": {"type": "integer", "minimum": 1},
                                    "cursor": {"type": "string"},
                                    "defect": {"enum": ["fixed", "cursor-loop", "missing-item"]},
                                },
                                "required": ["root", "limit", "defect"],
                            },
                            "outputSchema": {
                                "type": "object",
                                "properties": {
                                    "items": {"type": "array"},
                                    "next_cursor": {"type": ["string", "null"]},
                                },
                                "required": ["items", "next_cursor"],
                            },
                        },
                    ]
                }
                if self.headers.get("mcp-protocol-version") == "2026-07-28":
                    result.update({"cacheScope": "private", "ttlMs": 0, "resultType": "complete"})
                    if "/json/" in self.path or "/sse/" in self.path:
                        result["tools"] = []
                    if self.path.endswith("/incomplete"):
                        result.pop("ttlMs")
                        result.pop("resultType")
            else:
                root = Path(data["params"]["arguments"]["root"])
                if data["params"]["name"] == "list_records":
                    arguments = data["params"]["arguments"]
                    records = json.loads((root / "state.json").read_text())["records"]
                    offset = int(arguments.get("cursor", "0"))
                    end = offset + arguments["limit"]
                    items = records[offset:end]
                    cursor = str(end) if end < len(records) else None
                    if arguments["defect"] == "cursor-loop" and offset:
                        cursor = str(offset)
                    if arguments["defect"] == "missing-item" and offset:
                        items = items[:-1]
                    result = {
                        "content": [],
                        "structuredContent": {"items": items, "next_cursor": cursor},
                    }
                else:
                    (root / "note.txt").write_text("hello")
                    result = {
                        "content": [{"type": "text", "text": "done"}],
                        "structuredContent": {"written": True},
                    }
                if self.headers.get("mcp-protocol-version") == "2026-07-28":
                    result["resultType"] = "complete"
            body = json.dumps({"jsonrpc": "2.0", "id": data["id"], "result": result}).encode()
            content_type = "application/json"
            if "/sse/" in self.path:
                content_type = "text/event-stream"
                body = b": heartbeat\r\nevent: message\r\ndata: " + body + b"\r\n\r\n"
            self.send_response(200)
            self.send_header("Content-Type", content_type)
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


def target_json(tmp_path: Path, endpoint_url: str, revision: str) -> Path:
    target = tmp_path / "target.json"
    target.write_text(
        json.dumps(
            {
                "schema_version": "1",
                "id": "http",
                "maintainer_owned": True,
                "protocol_revision": revision,
                "transport": "streamable_http",
                "budgets": {"schema_seconds": 15},
                "execution": "endpoint",
                "identity": "test-http",
                "url": endpoint_url,
                "headers": {"Authorization": "FALTER_TEST_HTTP_TOKEN"},
            }
        )
    )
    return target


@pytest.mark.parametrize("framing", ["json", "sse"])
@pytest.mark.parametrize("fields", ["complete", "incomplete"])
def test_modern_http_inspection_checks_unmodified_wire_results(tmp_path, endpoint, framing, fields):
    url, _ = endpoint
    target = target_json(tmp_path, f"{url}/{framing}/{fields}", "2026-07-28")
    bundle = tmp_path / "wire"
    cli = CliRunner()
    run = cli.invoke(app, ["run", str(target), "--output", str(bundle)])
    expected = "pass" if fields == "complete" else "fail"
    # The wire failures are conclusive even when the SDK cannot finish reading the listing.
    assert run.exit_code == (0 if expected == "pass" else 2), run.output
    checks = {
        row["check_id"]: row["outcome"]
        for row in json.loads((bundle / "result.json").read_text())["checks"]
    }
    assert checks["P003"] == checks["P004"] == expected
    replay = cli.invoke(app, ["replay", str(bundle), "--reevaluate"])
    assert replay.exit_code == 0 and "identical" in replay.output


@pytest.mark.compatibility
@pytest.mark.parametrize("revision", ["2025-11-25", "2026-07-28"])
@pytest.mark.parametrize("sequence", [False, True])
def test_endpoint_exercise_and_replay(tmp_path: Path, endpoint, revision: str, sequence: bool):
    url, requests = endpoint
    target = target_json(tmp_path, url, revision)
    profile = tmp_path / "profile.json"
    profile.write_text(
        json.dumps(
            {
                "schema_version": "1",
                "id": "profile",
                "version": "1",
                "target_identity": "test-http",
                "tool_allowlist": ["write"],
                "seed_files": {},
                "scenarios": [
                    {
                        "id": "one",
                        "tool": "write",
                        "arguments": {"root": "${fixture}"},
                        "expected_files": {"note.txt": "hello"},
                    }
                ],
            }
        )
    )
    if sequence:
        selected = json.loads(profile.read_text())
        selected["scenarios"][0]["follow_up_calls"] = [
            {"id": "repeat", "tool": "write", "arguments": {"root": "${fixture}"}}
        ]
        profile.write_text(json.dumps(selected))
    bundle = tmp_path / "bundle"
    runner = CliRunner()
    result = runner.invoke(
        app, ["run", str(target), "--profile", str(profile), "--exercise", "--output", str(bundle)]
    )
    assert result.exit_code == 0, result.output
    data = json.loads((bundle / "result.json").read_text())
    assert data["checks"][0]["outcome"] == "pass"
    assert next(c for c in data["checks"] if c["check_id"].startswith("SC002"))["outcome"] == "pass"
    assert data["controls"]["execution"] == "endpoint"
    assert data["controls"]["process_group_cleanup"] is False
    assert "private-http-token" not in (bundle / "result.json").read_text()
    replay = runner.invoke(
        app, ["replay", str(bundle), "--trust-target", "--output", str(tmp_path / "replay")]
    )
    assert replay.exit_code == 0, replay.output
    calls = [request for request, _ in requests if request["method"] == "tools/call"]
    assert len(calls) == (4 if sequence else 2)
    if sequence:
        roots = [request["params"]["arguments"]["root"] for request in calls]
        assert roots[0] == roots[1]
        assert roots[2] == roots[3]
        assert roots[0] != roots[2]
    assert all(headers.get("Authorization") == "private-http-token" for _, headers in requests)


def test_http_inspection_in_subprocess(tmp_path: Path, endpoint):
    url, requests = endpoint
    target = target_json(tmp_path, url, "2025-11-25")
    bundle = tmp_path / "bundle"
    process = subprocess.run(
        [sys.executable, "-m", "falter.cli", "run", str(target), "--output", str(bundle)],
        capture_output=True,
        text=True,
        env=os.environ.copy(),
        timeout=90,
        check=False,
    )
    assert process.returncode == 0, process.stdout + process.stderr
    data = json.loads((bundle / "result.json").read_text())
    assert data["tools_exercised"] == []
    assert not any(request["method"] == "tools/call" for request, _ in requests)
