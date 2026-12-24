"""Reuse identifiers from a list or search result as hints for later calls."""

from typing import Any

LISTING_PREFIXES = ("list", "search", "find", "browse")
_KEYS = ("id", "path", "name", "uri", "url")
# No real path or identifier is longer. Every parameter of its kind gets a copy of the value, so a
# server that lists a huge one could fill the memory.
MAX_LISTED_LENGTH = 4096


def _first_item(structured: Any) -> dict[str, Any] | None:
    if isinstance(structured, list):
        return next((item for item in structured if isinstance(item, dict)), None)
    if isinstance(structured, dict):
        for value in structured.values():
            if isinstance(value, list):
                item = next((item for item in value if isinstance(item, dict)), None)
                if item is not None:
                    return item
    return None


def derive_hints(tool_name: str, structured: Any) -> dict[str, str | int]:
    """Take the first listed item's identifying fields. The caller stores them verbatim.

    Only tools whose name says they list or search are used, so a write tool's output is
    never turned into arguments. Each value lands under its field name and, for `path` and
    `uri`, under the matching parameter class.
    """
    if not tool_name.lower().startswith(LISTING_PREFIXES):
        return {}
    item = _first_item(structured)
    if item is None:
        return {}
    hints: dict[str, str | int] = {}
    for key in _KEYS:
        value = item.get(key)
        if isinstance(value, str) and len(value) > MAX_LISTED_LENGTH:
            continue
        if isinstance(value, str | int) and not isinstance(value, bool):
            hints[key] = value
    if "uri" in hints and "url" not in hints:
        hints["url"] = hints["uri"]
    return hints
