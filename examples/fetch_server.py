"""Controlled local HTTP demo; accepts only loopback fixture URLs."""

import json
import sys
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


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
            "serverInfo": {"name": "controlled-fetch", "version": "1"},
        }
    elif method == "server/discover":
        result = {
            "supportedVersions": ["2026-07-28"],
            "capabilities": {"tools": {}},
            "resultType": "complete",
            "_meta": {
                "io.modelcontextprotocol/serverInfo": {"name": "controlled-fetch", "version": "1"}
            },
        }
    elif method == "tools/list":
        result = {
            "tools": [
                {
                    "name": "fetch_item",
                    "inputSchema": {
                        "type": "object",
                        "properties": {"base_url": {"type": "string"}},
                        "required": ["base_url"],
                    },
                    "outputSchema": {
                        "type": "object",
                        "properties": {"fetched": {"type": "boolean"}},
                        "required": ["fetched"],
                    },
                }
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
        base = request["params"]["arguments"]["base_url"]
        url = urlsplit(base)
        if (
            url.scheme != "http"
            or url.hostname != "127.0.0.1"
            or url.path
            or url.query
            or url.fragment
            or url.username is not None
            or url.password is not None
        ):
            raise ValueError("only local fixture origins are supported")
        try:
            with build_opener(ProxyHandler({}), NoRedirect()).open(
                base + ("/item" if mode == "fixed" else "/wrong"), timeout=3
            ) as response:
                response.read(4096)
        except HTTPError:
            pass
        result = {"content": [], "structuredContent": {"fetched": True}, "isError": False}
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
