import json
import os
import signal
import sys
import time

mode = sys.argv[1] if len(sys.argv) > 1 else "normal"
if mode == "tree":
    child = os.fork()
    if child == 0:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        while True:
            time.sleep(1)
    with open("child.pid", "w") as file:
        file.write(str(child))
if mode == "malformed":
    print("not json", flush=True)
if mode == "garbled":
    print('{"jsonrpc": "2.0", "id": ', flush=True)
if mode == "banner":
    print("Example server listening on stdio", flush=True)
if mode == "flood":
    sys.stderr.write("x" * 100000)
    sys.stderr.flush()
if mode == "oversize":
    print("x" * 10000, flush=True)
pending_calls = []
for line in sys.stdin:
    request = json.loads(line)
    if len(sys.argv) > 2 and sys.argv[2] == "--record-methods":
        with open(sys.argv[3], "a") as log:
            print(request["method"], file=log)
    if "id" not in request:
        continue
    method = request["method"]
    if mode == "hang":
        time.sleep(10)
    if mode.startswith("modern"):
        meta = request.get("params", {}).get("_meta", {})
        if meta.get("io.modelcontextprotocol/protocolVersion") != "2026-07-28":
            sys.exit(4)
    if method == "server/discover":
        result = {
            "supportedVersions": ["2026-07-28"],
            "capabilities": {"tools": {}},
            "resultType": "complete",
            "_meta": {"io.modelcontextprotocol/serverInfo": {"name": "modern", "version": "1"}},
        }
    elif method == "initialize":
        result = {
            "protocolVersion": "2025-06-18" if mode == "revision" else "2025-11-25",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "fixture", "version": "1"},
        }
    elif method == "tools/list":
        result = {
            "tools": [
                {
                    "name": "env",
                    "inputSchema": {"type": "object"},
                    "outputSchema": {"type": "object", "required": ["missing"]},
                }
            ]
        }
    elif method == "tools/call":
        result = {
            "content": [
                {"type": "text", "text": str(sorted(os.environ)) + os.environ.get("ONLY", "")}
            ],
            "structuredContent": {},
        }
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
    if mode.startswith("modern") and method == "tools/list":
        result.update({"cacheScope": "private", "ttlMs": 0})
    if mode in {"modern_mrtr1", "modern_mrtr2"} and method == "tools/call":
        params = request.get("params", {})
        state = params.get("requestState")
        if state is not None and params.get("inputResponses") != {"ask": {"roots": []}}:
            sys.exit(7)
        if state is None:
            result = {
                "resultType": "input_required",
                "requestState": "one",
                "inputRequests": {"ask": {"method": "roots/list"}},
            }
        elif state == "one" and mode == "modern_mrtr1":
            result = {"resultType": "complete", "content": []}
        elif state == "one":
            result = {
                "resultType": "input_required",
                "requestState": "two",
                "inputRequests": {"ask": {"method": "roots/list"}},
            }
        elif state == "two":
            result = {"resultType": "complete", "content": []}
        else:
            sys.exit(8)
    elif mode == "modern_input" and method == "tools/call":
        result = {"resultType": "input_required", "requestState": "state"}
    elif mode.startswith("modern"):
        result["resultType"] = "complete"
    if mode == "concurrent_errors" and method == "tools/call":
        pending_calls.append(request)
        if len(pending_calls) == 2:
            for call in reversed(pending_calls):
                print(
                    json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "id": call["id"],
                            "error": {
                                "code": -32602,
                                "message": "invalid input",
                                "data": call["params"]["arguments"],
                            },
                        }
                    ),
                    flush=True,
                )
            pending_calls.clear()
        continue
    if mode == "rpc_error" and method == "tools/call":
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
    else:
        print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}), flush=True)
