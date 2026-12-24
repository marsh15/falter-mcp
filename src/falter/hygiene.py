"""Plain-text hygiene detectors: hidden control characters and leaked stack traces.

Both are advisory. They are deterministic signatures, not judgments about intent, and they
never change an exit code. Zero-width joiners and variation selectors are left alone because
ordinary text such as emoji uses them.
"""

import json
import re
from collections.abc import Iterator
from typing import Any

MAX_STRINGS = 2000
MAX_DEPTH = 12

_HIDDEN = {
    "ansi-escape": re.compile("\x1b"),
    "bidi-control": re.compile("[؜‎‏‪-‮⁦-⁩]"),
    "tag-character": re.compile("[\U000e0000-\U000e007f]"),
}
# The England, Scotland and Wales flags are the only emoji spelled with tag characters.
_FLAGS = re.compile(
    "\U0001f3f4(?:"
    + "|".join(
        "".join(chr(0xE0000 + ord(letter)) for letter in region)
        for region in ("gbeng", "gbsct", "gbwls")
    )
    + ")\U000e007f"
)
_STACK = {
    "python": re.compile(r"Traceback \(most recent call last\)"),
    # Frame lines are indented with spaces or tabs. `\s+` would also take line breaks, and
    # nested unbounded runs make the search quadratic on long hostile text.
    "node": re.compile(r"\n[ \t]+at [^\n]*:\d+:\d+"),
    "java": re.compile(r"\n[ \t]+at [\w.$<>]+\([\w.]+(:\d+)?\)"),
    "go": re.compile(r"goroutine \d+ \[|(^|\n)panic: "),
    "rust": re.compile(r"thread '[^']*' panicked at"),
}


def strings_in(value: Any, depth: int = 0) -> Iterator[str]:
    """Every string inside nested JSON values, keys included, within fixed bounds."""
    seen = 0
    stack: list[tuple[Any, int]] = [(value, depth)]
    while stack and seen < MAX_STRINGS:
        item, level = stack.pop()
        if isinstance(item, str):
            seen += 1
            yield item
        elif level < MAX_DEPTH and isinstance(item, dict):
            stack.extend((key, level + 1) for key in item)
            stack.extend((child, level + 1) for child in item.values())
        elif level < MAX_DEPTH and isinstance(item, list):
            stack.extend((child, level + 1) for child in item)


def find_hidden(value: Any) -> list[str]:
    """Which kinds of hidden control characters appear anywhere in `value`."""
    found = set()
    for text in strings_in(value):
        text = _FLAGS.sub("", text)
        for kind, pattern in _HIDDEN.items():
            if kind not in found and pattern.search(text):
                found.add(kind)
    return sorted(found)


def find_stack_trace(value: Any) -> list[str]:
    """Which runtimes' stack trace signatures appear in `value`."""
    found = set()
    for text in strings_in(value):
        for runtime, pattern in _STACK.items():
            if runtime not in found and pattern.search("\n" + text):
                found.add(runtime)
    return sorted(found)


def listing_hash(tools: list[dict[str, Any]]) -> str:
    """A digest of a tool listing that ignores the order the server returned it in."""
    import hashlib

    canonical = sorted(json.dumps(tool, sort_keys=True, ensure_ascii=True) for tool in tools)
    return hashlib.sha256("\n".join(canonical).encode()).hexdigest()
