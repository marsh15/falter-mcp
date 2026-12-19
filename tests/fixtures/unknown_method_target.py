"""A 2025-11-25 server whose answer to an unknown method is chosen by its first argument."""

import json
import sys
import time

mode = sys.argv[1]


def reply(request, **body):
    print(json.dumps({"jsonrpc": "2.0", "id": request["id"], **body}), flush=True)


for line in sys.stdin:
    request = json.loads(line)
    if "id" not in request:
        continue
    method = request["method"]
    if method == "initialize":
        reply(
            request,
            result={
                "protocolVersion": "2025-11-25",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "unknown-method", "version": "1"},
            },
        )
    elif method == "tools/list":
        tools = (
            []
            if mode == "inspection-result"
            else [{"name": "noop", "inputSchema": {"type": "object"}}]
        )
        reply(request, result={"tools": tools})
    elif mode == "correct":
        reply(request, error={"code": -32601, "message": "Method not found"})
    elif mode in {"result", "inspection-result"}:
        reply(request, result={})
    elif mode == "wrong-code":
        reply(request, error={"code": -32603, "message": "internal error"})
    elif mode == "silent":
        time.sleep(30)
    elif mode == "crash":
        sys.exit(5)
