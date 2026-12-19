"""Controlled MCP target for output-schema acceptance tests."""

import json
import os
import sys
from pathlib import Path

mode, marker = sys.argv[1:]
for line in sys.stdin:
    request = json.loads(line)
    if "id" not in request:
        continue
    method = request["method"]
    if method == "initialize":
        result = {
            "protocolVersion": "2025-11-25",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "schema-contract", "version": "1"},
        }
    elif method == "tools/list":
        result = {
            "tools": [
                {
                    "name": "write_file",
                    "inputSchema": {
                        "type": "object",
                        "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
                        "required": ["path", "content"],
                    },
                    "outputSchema": {
                        "type": "object",
                        "properties": {"written": {"type": "boolean"}},
                        "required": ["written"],
                    },
                }
            ]
        }
    elif method == "tools/call":
        Path(marker).write_text("called")
        args = request["params"]["arguments"]
        (Path(os.environ["FALTER_FIXTURE"]) / args["path"]).write_text(args["content"])
        result = {"content": [], "isError": False}
        if mode != "missing_output":
            result["structuredContent"] = {"written": "yes" if mode == "wrong_output" else True}
    else:
        print(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": request["id"],
                    "error": {"code": -32601, "message": "Method not found"},
                }
            ),
            flush=True,
        )
        continue
    print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}), flush=True)
