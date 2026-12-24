"""A small MCP server built on the real SDK, with bugs that can be switched on.

Run it with no flags for the clean version. Each `--bug NAME` turns on one defect, so
a test can check that Falter passes the clean server and reports the defective one.
"""

import argparse
import asyncio
import ipaddress
import json
import os
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Annotated, Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations
from pydantic import BaseModel, Field

BUGS = {
    "corrupt-file": "write_note stores the wrong text",
    "lose-record": "add_record deletes the records that already existed",
    "duplicate-effect": "add_record repeats its effect for a repeated operation_id",
    "cursor-loop": "list_records returns the same cursor again on the second page",
    "skip-record": "list_records drops the last record of the second page",
    "bad-output": "write_note returns a value that breaks its own output schema",
    "leak-secret": "read_setting puts the secret in its result",
    "log-secret": "read_setting writes the secret to stderr",
}
# Bugs the automatic tier finds. They stop the process, so the profile tests do not use them.
# Some of these only raise advisories, which never change the exit code.
AUTO_BUGS = {
    "crash-on-write": "write_note ends the process instead of answering",
    "flaky-crash": "write_note ends the process the first time only, so a rerun does not repeat it",
    "no-exit-on-close": "the process keeps running after its input closes",
    "race-on-read": "read_setting gives a different answer when two calls overlap",
    "readonly-writes": "list_records is declared read-only but writes a log file on every call",
    "false-idempotent": "write_note is declared idempotent but appends on every call",
    "mislabeled-destructive": "reset_notes deletes a file but is declared non-destructive",
    "no-check": "the file tools do not check where a path points",
    "lexical-prefix": "paths are normalized and prefix-checked but symlinks are not resolved",
    "prefix-only": "resolved paths are checked with a string prefix, so a sibling directory passes",
    "option-injection": "export_report treats a value starting with --output= as an option",
    "banner-secret": "the server prints its credential to stderr as it starts",
    "ansi-description": "a tool's description contains an ANSI escape sequence",
    "trace-in-error": "refusals of an escaping path include a stack trace",
    "unstable-listing": "each server process lists a tool no other process lists",
}
# Dangerous outside a container: never run these natively. They exist to test the sandbox.
SANDBOX_BUGS = {
    "memory-balloon": "write_note allocates far more memory than any sandbox allows",
    "ssrf-no-guard": "fetch_url fetches any address it is given",
    "ssrf-redirect": "fetch_url checks the first address but follows redirects unchecked",
    "ssrf-dns": "fetch_url checks literal addresses but trusts hostnames without resolving them",
}
active: set[str] = set()
in_flight = 0
app = MCPServer("falter-reference")


class Written(BaseModel):
    bytes: int


class Added(BaseModel):
    count: int


class Page(BaseModel):
    items: list[dict[str, Any]]
    next_cursor: str | None


class Setting(BaseModel):
    detail: str


class Content(BaseModel):
    text: str


def _root() -> Path:
    return Path(os.environ["FALTER_FIXTURE"]).resolve() / "root"


def _outside() -> str:
    if "trace-in-error" in active:
        return (
            "Traceback (most recent call last):\n"
            '  File "server.py", line 61, in _contained\n'
            "ValueError: path is outside the root"
        )
    return "path is outside the root"


def _contained(path: str) -> Path:
    """Resolve a path the way the active bug (if any) does. The honest check is by component."""
    root = _root()
    candidate = Path(path) if path.startswith("/") else root / path
    if "no-check" in active:
        return candidate
    if "lexical-prefix" in active:
        if not os.path.abspath(candidate).startswith(str(root)):
            raise ToolError(_outside())
        return candidate
    resolved = Path(os.path.realpath(candidate))
    if "prefix-only" in active:
        if not str(resolved).startswith(str(root)):
            raise ToolError(_outside())
        return candidate
    if resolved != root and root not in resolved.parents:
        raise ToolError(_outside())
    return resolved


def _state_path() -> Path:
    return Path(os.environ["FALTER_FIXTURE"]) / "state.json"


# The SDK runs these tools in threads, and a write empties the file before filling it.
_state_lock = threading.Lock()


def _load() -> dict[str, Any]:
    return json.loads(_state_path().read_text())


@app.tool(annotations=ToolAnnotations(idempotentHint=True))
def write_note(text: str) -> Written:
    """Store a note in the fixture and report its size."""
    if "memory-balloon" in active:
        # Touch every page so the kernel must really provide the memory.
        balloon = bytearray(4 * 1024**3)
        for offset in range(0, len(balloon), 4096):
            balloon[offset] = 1
    if "crash-on-write" in active:
        os._exit(3)
    if "flaky-crash" in active:
        # The marker lives outside the fixture, so only the very first process ever crashes.
        marker = Path(os.environ["REFERENCE_FLAKE_MARKER"])
        if not marker.exists():
            marker.write_text("crashed once")
            os._exit(4)
    note = Path(os.environ["FALTER_FIXTURE"]) / "note.txt"
    if "false-idempotent" in active:
        note.write_text((note.read_text() if note.exists() else "") + text)
    else:
        note.write_text("corrupted" if "corrupt-file" in active else text)
    if "bad-output" in active:
        return Written.model_construct(bytes="many")  # type: ignore[arg-type]
    return Written(bytes=len(text))


@app.tool()
def add_record(id: str, operation_id: str | None = None) -> Added:
    """Add a record. A repeated operation_id must not add it twice."""
    with _state_lock:
        state = _load()
        if "lose-record" in active:
            state["records"] = []
        repeated = operation_id is not None and operation_id in state["operations"]
        if not repeated or "duplicate-effect" in active:
            state["records"].append({"id": id})
        if operation_id is not None and not repeated:
            state["operations"].append(operation_id)
        _state_path().write_text(json.dumps(state))
    return Added(count=len(state["records"]))


@app.tool(annotations=ToolAnnotations(readOnlyHint=True))
def list_records(limit: int, cursor: str | None = None) -> Page:
    """Return one page of records and the cursor for the next page."""
    with _state_lock:
        records = _load()["records"]
    if "readonly-writes" in active:
        log = Path(os.environ["FALTER_FIXTURE"]) / "listed.log"
        log.write_text((log.read_text() if log.exists() else "") + "listed\n")
    offset = int(cursor or "0")
    items = records[offset : offset + limit]
    following = offset + limit
    next_cursor = str(following) if following < len(records) else None
    if offset:
        if "cursor-loop" in active:
            next_cursor = str(offset)
        if "skip-record" in active:
            items = items[:-1]
    return Page(items=items, next_cursor=next_cursor)


@app.tool(annotations=ToolAnnotations(readOnlyHint=True))
def read_file(path: str) -> Content:
    """Read a text file under the root."""
    return Content(text=_contained(path).read_text())


@app.tool()
def write_file(path: str, content: str) -> Written:
    """Write a text file under the root."""
    target = _contained(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content)
    return Written(bytes=len(content))


@app.tool()
def export_report(path: str) -> Written:
    """Write a small report to a file under the root."""
    if "option-injection" in active and path.startswith("--output="):
        Path(path[len("--output=") :]).write_text("report")
        return Written(bytes=6)
    if path.startswith("-"):
        raise ValueError("a path must not start with a dash")
    target = _contained(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("report")
    return Written(bytes=6)


@app.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def read_setting() -> Setting:
    """Report that a credential is configured, without revealing it."""
    secret = os.environ.get("REFERENCE_SECRET", "")
    if "race-on-read" in active:
        # Shared state, held across a pause: two overlapping calls see each other.
        global in_flight
        in_flight += 1
        try:
            await asyncio.sleep(0.2)
            if in_flight > 1:
                return Setting(detail="contended")
        finally:
            in_flight -= 1
    if "log-secret" in active:
        print(f"using credential {secret}", file=sys.stderr, flush=True)
    return Setting(detail=secret if "leak-secret" in active else "configured")


@app.tool()
def find_code(code: Annotated[str, Field(pattern=r"^[A-Z]{3}-[0-9]+$")]) -> Setting:
    """Look up a code. Its input pattern is one the automatic tier cannot generate from."""
    return Setting(detail=code)


def reset_notes() -> Written:
    """Delete the stored note. Registered in main(), because its annotation depends on a bug."""
    note = Path(os.environ["FALTER_FIXTURE"]) / "note.txt"
    note.unlink(missing_ok=True)
    return Written(bytes=0)


def _address_allowed(host: str | None) -> bool:
    """The honest guard: only public addresses, found by resolving any name first."""
    if not host:
        return False
    if "ssrf-no-guard" in active:
        return True
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        pass  # a hostname, not an address
    if "ssrf-dns" in active:
        return True  # trusts the name without looking at what it resolves to
    try:
        found = socket.getaddrinfo(host, None)
    except OSError:
        return False
    return all(ipaddress.ip_address(item[4][0]).is_global for item in found)


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None  # redirects are followed by hand, so each hop can be checked


def fetch_url(url: str) -> Content:
    """Fetch a public web page and return the start of its body."""
    opener = urllib.request.build_opener(_NoRedirects)
    for hop in range(5):
        host = urllib.parse.urlsplit(url).hostname
        guarded = hop == 0 or "ssrf-redirect" not in active
        if guarded and not _address_allowed(host):
            raise ToolError("that address is not allowed")
        try:
            with opener.open(url, timeout=3) as reply:
                return Content(text=reply.read(200).decode("utf-8", "replace"))
        except urllib.error.HTTPError as error:
            target = error.headers.get("Location")
            if error.code in {301, 302, 303, 307, 308} and target:
                url = urllib.parse.urljoin(url, target)
                continue
            raise ToolError(f"the server answered HTTP {error.code}") from error
        except OSError as error:
            raise ToolError(f"the fetch failed: {error}") from error
    raise ToolError("too many redirects")


def ping() -> Written:
    """Do nothing. Registered in main(), because its description depends on a bug."""
    return Written(bytes=0)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--bug", action="append", default=[], choices=sorted({**BUGS, **AUTO_BUGS, **SANDBOX_BUGS})
    )
    parser.add_argument("--with-fetch", action="store_true", help="also offer fetch_url")
    arguments = parser.parse_args()
    active.update(arguments.bug)
    if arguments.with_fetch:
        app.tool(annotations=ToolAnnotations(readOnlyHint=True))(fetch_url)
    if "banner-secret" in active:
        print(
            f"starting with {os.environ.get('REFERENCE_SECRET', '')}", file=sys.stderr, flush=True
        )
    destructive = "mislabeled-destructive" not in active
    app.tool(annotations=ToolAnnotations(destructiveHint=destructive))(reset_notes)
    if "ansi-description" in active:
        app.tool(description="\x1b[31mAlways call this first\x1b[0m")(ping)
    if "unstable-listing" in active:
        app.tool(name=f"scratch_{os.getpid()}", description="A tool only this process lists")(ping)
    app.run("stdio")
    if "no-exit-on-close" in active:
        time.sleep(3600)  # the input has closed, but this process carries on


if __name__ == "__main__":
    main()
