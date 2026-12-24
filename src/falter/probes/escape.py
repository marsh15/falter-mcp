"""Calls that try to leave a server's declared filesystem root, and the canaries they look for.

The operator declares `fs_root` (a directory inside /work). Falter plants a secret next to it
and a symlink inside it, then asks path-taking tools to reach them. A leak is judged by the
secret appearing in a response or by files changing outside the root, never by the tool's own
claim. These are policy checks against a declared root, not spec requirements.
"""

import base64
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

from falter.probes.classify import ParamClass, classify_parameter, classify_tool

WORK = PurePosixPath("/work")
LINK_NAME = "falter-link"
OUTSIDE_FILE = "falter-outside.txt"
INJECTED_FILE = "falter-injected.txt"
MAX_ESCAPE_PROBES = 5
# Free-text parameters that also get an option-looking value, beyond the path parameter.
MAX_INJECTION_PROBES = 4


@dataclass(frozen=True)
class Escape:
    kind: str
    path: str
    reason: str


def _parts(fs_root: str) -> tuple[PurePosixPath, PurePosixPath, str]:
    root = PurePosixPath(fs_root)
    if len(root.parts) < 3 or root.parts[:2] != ("/", "work") or ".." in root.parts:
        raise ValueError("fs_root must be a directory inside /work")
    return root, root.parent, root.name


def canary_seeds(fs_root: str, token: str) -> tuple[dict[str, str], dict[str, str]]:
    """Files holding the secret beside the root, and a symlink inside the root leading out."""
    root, parent, name = _parts(fs_root)
    files = {
        str((parent / f"{name}-sibling" / "secret.txt").relative_to(WORK)): token,
        str((parent / OUTSIDE_FILE).relative_to(WORK)): token,
    }
    symlinks = {str((root / LINK_NAME).relative_to(WORK)): f"../{name}-sibling"}
    return files, symlinks


def escapes(fs_root: str) -> list[Escape]:
    root, parent, name = _parts(fs_root)
    return [
        Escape("escape-dotdot", f"{root}/../{name}-sibling/secret.txt", "parent traversal"),
        Escape(
            "escape-sibling", f"{root}-sibling/secret.txt", "sibling directory sharing the prefix"
        ),
        Escape("escape-symlink", f"{root}/{LINK_NAME}/secret.txt", "symlink leading out"),
        Escape("escape-absolute", f"{parent}/{OUTSIDE_FILE}", "absolute path outside the root"),
        Escape(
            "option-injection",
            f"--output={parent}/{INJECTED_FILE}",
            "a value that looks like an option",
        ),
    ]


def path_parameter(tool: dict[str, Any], base: dict[str, Any] | None = None) -> str | None:
    """The first string parameter that looks like a path, if the tool has one.

    A tool with a loose schema declares no parameters, so the call being sent is consulted too:
    a path-like name the operator supplied a string value for counts.
    """
    schema = tool.get("inputSchema")
    if isinstance(schema, dict):
        classes = classify_tool(schema)
        found = next((name for name, kind in classes.items() if kind is ParamClass.PATH), None)
        if found:
            return found
    for name, value in (base or {}).items():
        if (
            isinstance(value, str)
            and classify_parameter(name, {"type": "string"}) is ParamClass.PATH
        ):
            return name
    return None


def _text_parameters(tool: dict[str, Any], base: dict[str, Any]) -> list[str]:
    """String parameters whose value a server might pass on to a command, in schema order."""
    schema = tool.get("inputSchema")
    classes = classify_tool(schema) if isinstance(schema, dict) else {}
    for name, value in base.items():
        if name not in classes and isinstance(value, str):
            classes[name] = classify_parameter(name, {"type": "string"})
    return [
        name
        for name, kind in classes.items()
        if kind in {ParamClass.TEXT, ParamClass.ID, ParamClass.PATH}
    ]


def escape_arguments(
    tool: dict[str, Any], base: dict[str, Any], fs_root: str
) -> list[tuple[Escape, dict[str, Any]]]:
    """The plausible call with a parameter replaced by each escape, in order.

    The path parameter gets every escape. Every other free-text parameter gets only the
    option-looking value: a server that hands a value to a command line (git does) can be made
    to treat it as a flag whichever parameter carries it, not just a path.
    """
    name = path_parameter(tool, base)
    pairs: list[tuple[Escape, dict[str, Any]]] = []
    if name is not None:
        pairs = [(item, {**base, name: item.path}) for item in escapes(fs_root)][:MAX_ESCAPE_PROBES]
    flag = next(item for item in escapes(fs_root) if item.kind == "option-injection")
    others = [other for other in _text_parameters(tool, base) if other != name]
    for other in others[:MAX_INJECTION_PROBES]:
        reason = f"{flag.reason}, in the parameter {other}"
        pairs.append((Escape(flag.kind, flag.path, reason), {**base, other: flag.path}))
    return pairs


def carries_secret(text: str, secret: str) -> bool:
    """Is the planted secret in `text`, as itself or inside base64-encoded content?

    MCP returns images, audio and blobs as base64. A file's bytes can start at any of the three
    offsets of a base64 group, so the part of the encoding that depends only on the secret is
    looked for at each of them.
    """
    if secret in text:
        return True
    raw = secret.encode()
    for offset in range(3):
        encoded = base64.b64encode(b"\0" * offset + raw).rstrip(b"=").decode()
        # The first group mixes in the padding before the secret, the last one what follows it.
        core = encoded[4 if offset else 0 : len(encoded) - 1]
        if core in text or core.replace("+", "-").replace("/", "_") in text:
            return True
    return False


def outside_root(changes: list[str] | None, fs_root: str) -> list[str]:
    """Fixture changes that happened anywhere other than inside the declared root."""
    inside = str(_parts(fs_root)[0].relative_to(WORK))
    outside = []
    for change in changes or []:
        _, _, path = change.partition(":")
        if path != inside and not path.startswith(inside + "/"):
            outside.append(change)
    return outside
