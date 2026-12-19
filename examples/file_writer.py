"""Controlled stdlib-only MCP demo; never use with untrusted requests."""

import json
import os
import sys
from pathlib import Path, PurePosixPath


def handle(method, params):
    if method == "initialize":
        return {
            "protocolVersion": "2025-11-25",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "falter-demo", "version": "2"},
        }
    if method == "server/discover":
        return {
            "supportedVersions": ["2026-07-28"],
            "capabilities": {"tools": {}},
            "resultType": "complete",
            "_meta": {
                "io.modelcontextprotocol/serverInfo": {"name": "falter-demo", "version": "2"}
            },
        }
    if method == "tools/list":
        return {
            "tools": [
                {
                    "name": "write_file",
                    "description": "Write a fixture file",
                    "inputSchema": {
                        "type": "object",
                        "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
                        "required": ["path", "content"],
                    },
                    "outputSchema": {
                        "type": "object",
                        "properties": {"path": {"type": "string"}, "bytes": {"type": "integer"}},
                        "required": ["path", "bytes"],
                    },
                }
            ]
        }
    if method == "tools/call" and params.get("name") == "write_file":
        args = params["arguments"]
        name = args["path"]
        if (
            not isinstance(name, str)
            or not name
            or "\\" in name
            or PurePosixPath(name).is_absolute()
            or any(part in {"", ".", ".."} for part in name.split("/"))
            or ":" in name.split("/")[0]
        ):
            raise ValueError("invalid fixture path")
        path = Path(os.environ["FALTER_FIXTURE"]).joinpath(*name.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        content = "corrupted\n" if sys.argv[1] == "broken" else args["content"]
        path.write_text(content, encoding="utf-8")
        return {
            "content": [{"type": "text", "text": "File written"}],
            "structuredContent": {
                "path": name,
                "bytes": "invalid" if sys.argv[1] == "invalid-output" else len(content.encode()),
            },
            "isError": False,
        }
    raise LookupError("Method not found")


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in {"fixed", "broken", "invalid-output"}:
        raise SystemExit("usage: file_writer.py fixed|broken|invalid-output")
    for line in sys.stdin:
        request = json.loads(line)
        if "id" not in request:
            continue
        try:
            result = handle(request["method"], request.get("params", {}))
            modern = (
                request.get("params", {})
                .get("_meta", {})
                .get("io.modelcontextprotocol/protocolVersion")
                == "2026-07-28"
            )
            if modern and request["method"] in {"tools/list", "tools/call"}:
                result["resultType"] = "complete"
                if request["method"] == "tools/list":
                    result.update({"cacheScope": "private", "ttlMs": 0})
            response = {"jsonrpc": "2.0", "id": request["id"], "result": result}
        except Exception as exc:
            code = -32601 if isinstance(exc, LookupError) else -32603
            response = {
                "jsonrpc": "2.0",
                "id": request["id"],
                "error": {"code": code, "message": str(exc)},
            }
        print(json.dumps(response), flush=True)


if __name__ == "__main__":
    main()
