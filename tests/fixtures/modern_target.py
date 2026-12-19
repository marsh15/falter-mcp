"""A modern-era (2026-07-28) server whose results can be made to break the spec."""

import json
import sys

mode = sys.argv[1] if len(sys.argv) > 1 else "clean"
names = ["ok_tool", "bad name!", "ok_tool"] if mode == "bad-names" else ["ok_tool"]


def listing() -> dict:
    result: dict = {
        "tools": [{"name": name, "inputSchema": {"type": "object"}} for name in names],
        "resultType": "complete",
        "ttlMs": 1000,
        "cacheScope": "private",
    }
    if mode == "no-result-type":
        del result["resultType"]
    if mode == "no-ttl":
        del result["ttlMs"]
    if mode == "negative-ttl":
        result["ttlMs"] = -5
    if mode == "bad-scope":
        result["cacheScope"] = "global"
    return result


for line in sys.stdin:
    request = json.loads(line)
    if "id" not in request:
        continue
    if request["method"] == "server/discover":
        result = {
            "supportedVersions": ["2026-07-28"],
            "capabilities": {"tools": {}},
            "resultType": "complete",
            "_meta": {"io.modelcontextprotocol/serverInfo": {"name": "modern", "version": "1"}},
        }
    elif request["method"] == "tools/list":
        result = listing()
    elif request["method"] == "tools/call":
        result = {"content": [], "resultType": "complete"}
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
