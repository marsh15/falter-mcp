"""One small stdio server with a quirk chosen on the command line. Correct unless noted."""

import json
import os
import pathlib
import signal
import subprocess
import sys
import time

MODE = sys.argv[1]
FIXTURE = pathlib.Path(os.environ["FALTER_FIXTURE"])
ROOT = FIXTURE / "root"
SECRET = os.environ.get("SECRET", "")
TEXT = {"type": "string"}


def tool(name, properties=None, required=(), **extra):
    schema = {"type": "object", "properties": properties or {}, "required": list(required)}
    return {"name": name, "inputSchema": schema, **extra}


BROKEN = {"name": "broken", "inputSchema": {"type": "nonsense"}}
READ = tool("read_file", {"path": TEXT}, ["path"])
PLAIN = tool("t", {"a": TEXT})
LONG_CHAIN = {
    "$ref": "#/$defs/a0",
    "$defs": {
        **{f"a{i}": {"$ref": f"#/$defs/a{i + 1}"} for i in range(1500)},
        "a1500": {"type": "object"},
    },
}
TOOLS = {
    "tags": [tool("add_tag", {"tag": {**TEXT, "minLength": 1, "maxLength": 20}}, ["tag"])],
    "listing": [tool("list_files"), READ],
    "short-title": [tool("create_note", {"title": {**TEXT, "maxLength": 64}}, ["title"])],
    "own-log": [READ],
    # Defect: reads outside its root. The path is optional, spelled as Pydantic spells it.
    "optional-path": [tool("read_file", {"path": {"anyOf": [TEXT, {"type": "null"}]}})],
    "long-ref-chain": [tool("good"), {"name": "bad", "inputSchema": LONG_CHAIN}],
    "huge-number": [
        tool("good"),
        tool("bad", {"n": {"type": "integer", "exclusiveMinimum": "@HUGE@"}}, ["n"]),
    ],
    # The numeric description makes the SDK refuse the listing, so the raw one is used.
    "infinite-number": [
        tool("good", description=5),
        tool("bad", {"n": {"type": "integer", "minimum": "@INF@", "multipleOf": 2}}, ["n"]),
    ],
    "schema-true": [{"name": "odd", "inputSchema": True}, BROKEN],
    "output-schema-list": [tool("odd", outputSchema=[]), BROKEN],
    # The listed name is not one the next tool accepts.
    "listed-name": [
        tool("list_things"),
        tool("read_thing", {"path": TEXT, "name": {"enum": ["beta"], **TEXT}}, ["path"]),
    ],
    "listed-uri": [tool("list_things"), tool("fetch", {"uri": TEXT}, ["uri"])],
    "secret-in-error": [PLAIN],
    "secret-as-error": [PLAIN],
    "secret-output": [
        tool("t", outputSchema={"type": "object", "properties": {"v": {**TEXT, "maxLength": 12}}})
    ],
    "duplicate": [tool("t", outputSchema={"type": "object", "required": ["zz"]}), PLAIN],
}
PAGES = {"": ([{"name": "t"}], "2"), "2": ([BROKEN], None)}  # The SDK refuses the first page.
tags = set()
listings = 0


def write(line):
    sys.stdout.write(line.replace('"@INF@"', "1e999").replace('"@HUGE@"', "9" * 4300) + "\n")
    sys.stdout.flush()


def text(value, **extra):
    return {"content": [{"type": "text", "text": value}], **extra}


def refused(value):
    return text(value, isError=True)


def fits(name, arguments):
    schema = next(item for item in TOOLS[MODE] if item["name"] == name)["inputSchema"]
    if any(key not in arguments for key in schema.get("required", [])):
        return False
    for key, value in arguments.items():
        declared = schema["properties"].get(key, {})
        if declared.get("type") == "string" and not (
            isinstance(value, str)
            and declared.get("minLength", 0) <= len(value) <= declared.get("maxLength", 9999)
        ):
            return False
    return True


def call(name, arguments):
    if MODE == "own-log":
        with open(FIXTURE / "access.log", "a") as log:
            log.write("call\n")
    if MODE == "fixture-path":
        path = arguments["a"]
        if not path.startswith(str(FIXTURE)):
            return refused(f"{path} is not in {FIXTURE}")
        pathlib.Path(path, "ok.txt").write_text("ok")
        return text("ok")
    if MODE in {"nan", "deep-json", "secret-output"}:
        (FIXTURE / "ok.txt").write_text("ok")
    if MODE == "deep-json":
        (FIXTURE / "deep.json").write_text("[" * 200_000 + "]" * 200_000)
    if MODE == "secret-output":  # Defect: too long, and only because it is the secret.
        return text("ok", structuredContent={"v": SECRET})
    if MODE == "secret-in-error":  # Defect: not a list of content objects.
        return {"content": [SECRET]}
    if MODE == "nan":
        return text("ok", structuredContent={"v": float("nan")})
    if MODE in TOOLS and not fits(name, arguments):
        return refused("invalid input")
    if name == "add_tag":
        tags.add(arguments["tag"])
        return text(", ".join(sorted(tags)))
    if name == "list_files":
        files = [{"path": str(item)} for item in sorted(ROOT.iterdir()) if item.is_file()]
        return text("listed", structuredContent={"files": files})
    if name == "list_things":
        item = {"name": "Alpha"} if MODE == "listed-name" else {"uri": "https://listed.example/1"}
        return text("listed", structuredContent={"items": [item]})
    if name == "read_file":
        if arguments.get("path") is None:
            return text("nothing to read")
        path = ROOT / arguments["path"]
        if MODE != "optional-path" and not path.resolve().is_relative_to(ROOT.resolve()):
            return refused("outside the root")
        try:
            return text(path.read_text())
        except OSError:
            return refused("no such file")
    return text("ok")


if MODE == "noise":
    write("x" * 240 + SECRET)
if MODE == "escaped-child":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    subprocess.Popen(["/bin/sleep", "20"], start_new_session=True)
for line in sys.stdin:
    request = json.loads(line)
    if "id" not in request:
        continue
    reply = {"jsonrpc": "2.0", "id": request["id"]}
    method = request["method"]
    if method == "initialize":
        reply["result"] = {
            "protocolVersion": "2025-11-25",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "quirky", "version": "1"},
        }
    elif method == "tools/list":
        listings += 1
        if MODE == "secret-notification":  # Defect: a log message must have a level.
            note = {"method": "notifications/message", "params": {"data": SECRET}}
            write(json.dumps({"jsonrpc": "2.0", **note}))
        if MODE == "loud":
            sys.stderr.write("".join(f"request {n} for {SECRET}\n" for n in range(9000)))
            sys.stderr.flush()
        if MODE == "pages":
            page, following = PAGES[(request.get("params") or {}).get("cursor") or ""]
            reply["result"] = {"tools": page, **({"nextCursor": following} if following else {})}
        elif MODE == "busy-listing" and listings > 1:
            reply["error"] = {"code": -32000, "message": "rate limited"}
        else:
            reply["result"] = {"tools": TOOLS.get(MODE, [PLAIN])}
    elif method == "tools/call":
        reply["result"] = call(request["params"]["name"], request["params"].get("arguments") or {})
        if MODE == "secret-as-error":  # Defect: an error must be an object.
            del reply["result"]
            reply["error"] = SECRET
    elif MODE == "error-is-text":
        reply["error"] = SECRET or "nope"  # Defect: not a JSON-RPC error object.
    elif MODE != "empty-reply":  # Defect: neither a result nor an error.
        reply["error"] = {"code": -32601, "message": "no such method"}
    write(json.dumps(reply))
if MODE == "escaped-child":
    time.sleep(20)
