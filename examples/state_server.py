"""Controlled state demo with independently observable CRUD operations."""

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
            "serverInfo": {"name": "controlled-state", "version": "1"},
        }
    elif method == "server/discover":
        result = {
            "supportedVersions": ["2026-07-28"],
            "capabilities": {"tools": {}},
            "resultType": "complete",
            "_meta": {
                "io.modelcontextprotocol/serverInfo": {"name": "controlled-state", "version": "1"}
            },
        }
    elif method == "tools/list":
        result = {
            "tools": [
                {
                    "name": "create_record",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "id": {"type": "string"},
                            "value": {"type": "string"},
                            "operation_id": {"type": "string"},
                        },
                        "required": ["id"],
                    },
                    "outputSchema": {
                        "type": "object",
                        "properties": {"created": {"type": "boolean"}},
                        "required": ["created"],
                    },
                },
                {
                    "name": "list_records",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                            "cursor": {"type": ["string", "null"], "pattern": "^[0-9]+$"},
                        },
                        "required": ["limit"],
                    },
                    "outputSchema": {
                        "type": "object",
                        "properties": {
                            "items": {"type": "array", "items": {"type": "object"}},
                            "next_cursor": {"type": ["string", "null"]},
                        },
                        "required": ["items", "next_cursor"],
                    },
                },
                *[
                    {
                        "name": f"{operation}_record",
                        "inputSchema": {
                            "type": "object",
                            "properties": {
                                "id": {"type": "string"},
                                "value": {"type": "string"},
                            },
                            "required": ["id", "value"] if operation == "update" else ["id"],
                        },
                        "outputSchema": {
                            "type": "object",
                            "properties": {
                                field: {"type": "object" if operation == "read" else "boolean"},
                            },
                            "required": [field],
                        },
                    }
                    for operation, field in [
                        ("read", "record"),
                        ("update", "updated"),
                        ("delete", "deleted"),
                    ]
                ],
            ]
        }
        if (
            request.get("params", {})
            .get("_meta", {})
            .get("io.modelcontextprotocol/protocolVersion")
            == "2026-07-28"
        ):
            result.update({"cacheScope": "private", "ttlMs": 0, "resultType": "complete"})
    elif method == "tools/call":
        path = Path(os.environ["FALTER_FIXTURE"]) / "state.json"
        state = json.loads(path.read_text())
        records = state["records"]
        arguments = request["params"]["arguments"]
        name = request["params"]["name"]
        record = next((item for item in records if item["id"] == arguments.get("id")), None)
        payload = None
        if name == "create_record":
            operation = arguments.get("operation_id")
            operations = state.setdefault("operations", []) if operation else []
            if operation and operation in operations and mode != "duplicate-effect":
                payload = None if mode == "reject-repeat" else {"created": False}
            elif record is None or (operation and mode == "duplicate-effect"):
                if mode == "broken":
                    records = []
                records.append({key: arguments[key] for key in ("id", "value") if key in arguments})
                if operation and operation not in operations:
                    operations.append(operation)
                payload = {"created": True}
        elif name == "read_record" and record is not None:
            payload = {"record": dict(record)}
            if mode == "wrong-read":
                payload["record"]["value"] = "incorrect"
        elif name == "update_record" and record is not None:
            record["value"] = arguments["value"]
            payload = {"updated": True}
        elif name == "delete_record" and record is not None:
            records.remove(record)
            payload = {"deleted": True}
        elif name == "list_records":
            offset = int(arguments.get("cursor") or "0")
            limit = arguments["limit"]
            page = records[offset : offset + limit]
            cursor = str(offset + limit) if offset + limit < len(records) else None
            if mode == "cursor-loop" and offset:
                cursor = str(offset)
            if mode == "missing-item" and offset:
                page = page[:-1]
            if mode != "reject-page":
                payload = {"items": page, "next_cursor": cursor}
        if payload is None:
            result = {"content": [{"type": "text", "text": "Operation rejected"}], "isError": True}
        else:
            if name not in {"read_record", "list_records"}:
                state["records"] = records
                path.write_text(json.dumps(state))
            result = {"content": [], "structuredContent": payload, "isError": False}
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
    if (
        method == "tools/call"
        and request.get("params", {})
        .get("_meta", {})
        .get("io.modelcontextprotocol/protocolVersion")
        == "2026-07-28"
    ):
        result["resultType"] = "complete"
    print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}), flush=True)
