"""A server like an old real one: draft-07 schemas with no properties and no type.

It refuses to start unless its root directory exists, and reads whatever path it is given.
"""

import json
import os
import sys
from pathlib import Path

root = Path(os.environ["FALTER_FIXTURE"]) / "root"
if not root.is_dir():
    print(f"Error accessing directory {root}", file=sys.stderr)
    sys.exit(1)

LOOSE = {"$schema": "http://json-schema.org/draft-07/schema#"}
TOOLS = [
    {"name": "read_file", "description": "Read a file", "inputSchema": LOOSE},
    {"name": "list_allowed_directories", "description": "Show the root", "inputSchema": LOOSE},
]


def call(name: str, arguments: dict) -> dict:
    if name == "list_allowed_directories":
        text = str(root)
    else:
        path = arguments.get("path")
        if not isinstance(path, str):
            return {"content": [{"type": "text", "text": "path is required"}], "isError": True}
        try:
            text = Path(path).read_text()
        except OSError as exc:
            return {"content": [{"type": "text", "text": str(exc)}], "isError": True}
    return {"content": [{"type": "text", "text": text}], "isError": False}


for line in sys.stdin:
    request = json.loads(line)
    if "id" not in request:
        continue
    method = request["method"]
    if method == "initialize":
        result = {
            "protocolVersion": "2025-11-25",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "loose", "version": "1"},
        }
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        params = request["params"]
        result = call(params["name"], params.get("arguments") or {})
    else:
        print(
            json.dumps(
                {"jsonrpc": "2.0", "id": request["id"], "error": {"code": -32601, "message": "no"}}
            ),
            flush=True,
        )
        continue
    print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}), flush=True)
