"""Detect exact operator-provided sentinel values without reporting the values."""

import json
import re
from typing import Any

from falter.errors import TargetError

MAX_PATTERN_BYTES = 64 * 1024


_UNICODE_ESCAPE = re.compile(r"\\u([0-9a-f]{4})")


def _forms(value: str) -> set[str]:
    """The value as written raw and inside a JSON string by common encoders.

    Besides Python's own output this covers an escaped solidus (`\\/`, PHP's default) and
    upper-case `\\uXXXX` escapes. It is for catching accidental leaks: a server that means to
    hide a value can always encode it some other way.
    """
    forms = {value}
    for ascii_only in (True, False):
        encoded = json.dumps(value, ensure_ascii=ascii_only)[1:-1]
        upper = _UNICODE_ESCAPE.sub(lambda match: "\\u" + match.group(1).upper(), encoded)
        for form in (encoded, upper):
            forms.update((form, form.replace("/", "\\/")))
    return forms


def redact_text(text: str, values: list[str]) -> str:
    """Redact literal values and their JSON string escape representations."""
    patterns = {form for value in values if value for form in _forms(value)}
    for pattern in sorted(patterns, key=len, reverse=True):
        text = text.replace(pattern, "[REDACTED]")
    return text


class SecretObserver:
    def __init__(self, values: dict[str, str]):
        self._patterns: list[tuple[str, bytes]] = []
        self._carry: dict[tuple[str, object | None], bytes] = {}
        self._events: set[tuple[str, str]] = set()
        for source, value in values.items():
            if not value:
                continue
            forms = {form.encode("utf-8") for form in _forms(value)}
            if any(len(pattern) > MAX_PATTERN_BYTES for pattern in forms):
                raise TargetError(f"environment reference {source} exceeds sentinel byte limit")
            self._patterns.extend((source, pattern) for pattern in forms)
        self._carry_limit = max((len(pattern) - 1 for _, pattern in self._patterns), default=0)

    def feed(self, channel: str, chunk: bytes, *, stream: object | None = None) -> None:
        key = (channel, stream)
        data = self._carry.get(key, b"") + chunk
        for source, pattern in self._patterns:
            if pattern in data:
                self._events.add((source, channel))
        self._carry[key] = data[-self._carry_limit :] if self._carry_limit else b""

    @property
    def events(self) -> list[dict[str, Any]]:
        return [{"source": source, "channel": channel} for source, channel in sorted(self._events)]
