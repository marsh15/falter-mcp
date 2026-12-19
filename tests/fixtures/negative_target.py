import json
import os
import sys
from pathlib import Path

mode = sys.argv[1]
for line in sys.stdin:
    request = json.loads(line)
    if "id" not in request:
        continue
    method = request["method"]
    if method == "initialize":
        result = {
            "protocolVersion": "2025-11-25",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "negative-test", "version": "1"},
        }
    elif method == "tools/list":
        result = {
            "tools": [
                {
                    "name": "write",
                    "inputSchema": {
                        "type": "object",
                        "properties": {"value": {"type": "string"}},
                        "required": ["value"],
                    },
                }
            ]
        }
    elif method == "tools/call":
        if mode == "effect-before-error":
            Path("forbidden.txt").write_text("created")
        if mode == "log-sensitive":
            print(os.environ["VALUE"], file=sys.stderr, flush=True)
        if mode == "reject-rpc":
            print(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": request["id"],
                        "error": {"code": -32602, "message": "bad arguments"},
                    }
                ),
                flush=True,
            )
            continue
        if mode in {"reject-tool", "effect-before-error"}:
            result = {"content": [{"type": "text", "text": "rejected"}], "isError": True}
        else:
            value = os.environ["VALUE"] if mode == "echo-sensitive" else "ok"
            result = {"content": [{"type": "text", "text": value}]}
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
