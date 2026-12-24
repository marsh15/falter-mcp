"""Detect exact operator-provided sentinel values without reporting the values."""

import json
import re
from bisect import bisect_right
from functools import cached_property
from typing import Any

from falter.errors import TargetError

MAX_PATTERN_BYTES = 64 * 1024
REDACTED = "[REDACTED]"
# Ends a text that `shortened` cut. Only there can the beginning of a value be a cut-off value:
# anywhere else it is ordinary text, such as `postgres` and a `postgres://` connection string.
CUT = " [cut]"
# How much of a cut-off value must be left before it is worth hiding.
MIN_PARTIAL = 8
# A line of a multi-line value is hidden on its own when it is at least this long.
MIN_LINE = 16
# The longest spelling of one character the observer still follows when it arrives in two chunks:
# three levels of \uXXXX escapes around each other.
_LONGEST_SPELLING = 24

# Encoders differ in what they escape: Python escapes non-ASCII, PHP the solidus, Go `&`, `<` and
# `>`, .NET `+` and quotes, and JSON carried as text inside JSON adds backslashes at every level.
# So values are compared with every escape undone, however it was spelled. The quantifiers are
# possessive: hostile text cannot make this take more than linear time.
_RUN = r"(?:\\++(?:u005[cC])*+)++"
_HEX = "[0-9a-fA-F]"
_ESCAPE = re.compile(
    rf"{_RUN}(?:u([dD][89abAB]{_HEX}{{2}}){_RUN}u([dD][c-fC-F]{_HEX}{{2}})"
    rf"|u({_HEX}{{4}})|([bfnrt]))?"
)
_CUT_ESCAPE = re.compile(
    rf"{_RUN}(?:u[dD][89abAB]{_HEX}{{2}}(?:{_RUN}(?:u{_HEX}{{0,3}})?)?|u{_HEX}{{0,3}})?\Z"
)
_BACKSLASHES = re.compile(_RUN)
_SHORT = {"b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t"}


def _decoded(match: re.Match[str]) -> str:
    """What one escape stands for. Backslashes that escape nothing further are left out."""
    high, low, unit, short = match.groups()
    if high:
        return bytes.fromhex(high + low).decode("utf-16-be")
    if unit:
        char = chr(int(unit, 16))
        return "" if char == "\\" else char
    return _SHORT[short] if short else ""


def _plain(text: str) -> str:
    return _ESCAPE.sub(_decoded, text) if "\\" in text else text


def _after_backslash(value: str) -> tuple[str, int] | None:
    """How `value` reads in the plain form when a backslash comes right before it.

    In JSON for `C:\\token` the `t` looks like the end of an escaped tab, so a value starting that
    way is there without its first letter. Returns that form and how many characters of the value
    the escape took, or None for a value that cannot be mistaken.
    """
    taken = _ESCAPE.match("\\" + value)
    if taken is None or taken.lastindex is None:
        return None
    return _decoded(taken) + value[taken.end() - 1 :], taken.end() - 1


class _Origins:
    """Where each character of `_plain(text)` was written in `text`."""

    def __init__(self, text: str):
        self.text = text
        self.plain_starts: list[int] = []
        self.tokens: list[tuple[int, int, int]] = []  # start, end, characters it stands for
        removed = 0
        for match in _ESCAPE.finditer(text):
            size = len(_decoded(match))
            self.plain_starts.append(match.start() - removed)
            self.tokens.append((match.start(), match.end(), size))
            removed += match.end() - match.start() - size

    def character(self, index: int) -> tuple[int, int]:
        """The start and end in the text of one character of the plain form."""
        found = bisect_right(self.plain_starts, index) - 1
        if found < 0:
            return index, index + 1
        start, end, size = self.tokens[found]
        beyond = index - self.plain_starts[found] - size
        return (start, end) if beyond < 0 else (end + beyond, end + beyond + 1)

    def is_literal(self, index: int, letters: int) -> bool:
        """Can the last `letters` of the escape at `index` be text after a literal backslash?

        A literal backslash is written as an even number of them at every level of nesting, or
        spelled as a code.
        """
        found = bisect_right(self.plain_starts, index) - 1
        if found < 0 or self.plain_starts[found] != index:
            return False
        start, end, size = self.tokens[found]
        run = self.text[start : end - letters]
        # A chunk may have begun inside the run, and then its length says nothing.
        possible = run.count("\\") % 2 == 0 or "u005" in run or start == 0
        return size == 1 and possible and _BACKSLASHES.fullmatch(run) is not None

    def with_run_before(self, place: int) -> int:
        """`place`, or the start of the bare run of backslashes that ends there."""
        found = bisect_right(self.tokens, (place,)) - 1
        if found >= 0 and self.tokens[found][1:] == (place, 0):
            return self.tokens[found][0]
        return place


class _Text:
    """A text to search for several values, with what is worked out about it only once."""

    def __init__(self, text: str):
        self.text = text
        self.plain = _plain(text)

    @cached_property
    def origins(self) -> _Origins:
        return _Origins(self.text)


def _spans(searched: _Text, value: str) -> list[tuple[int, int]]:
    """Every place `value` occurs in a text, as itself or with any of its characters escaped."""
    text, plain = searched.text, searched.plain
    spans = []
    at = text.find(value)
    while at >= 0:
        spans.append((at, at + len(value)))
        at = text.find(value, at + len(value))
    wanted = _plain(value)
    at = plain.find(wanted) if wanted and "\\" in text else -1
    while at >= 0:
        origins = searched.origins
        start = origins.character(at)[0]
        end = origins.character(at + len(wanted) - 1)[1]
        if value[0] == "\\":
            start = origins.with_run_before(start)
        if value[-1] == "\\":
            run = _BACKSLASHES.match(text, end)
            end = run.end() if run else end
        # The plain form leaves backslashes out, and every spelling of the value has at least as
        # many as the value itself. This keeps `DOMAINuser` from passing for `DOMAIN\user`.
        found = text.count("\\", start, end) >= value.count("\\")
        if found:
            spans.append((start, end))
        at = plain.find(wanted, at + (len(wanted) if found else 1))
    if "\\" in text and (mistaken := _after_backslash(wanted)):
        form, letters = mistaken
        at = plain.find(form)
        while at >= 0:
            origins = searched.origins
            if origins.is_literal(at, letters):
                start = origins.character(at)[1] - letters
                end = origins.character(at + len(form) - 1)[1]
                if text.count("\\", start, end) >= value.count("\\"):  # As above.
                    spans.append((start, end))
            at = plain.find(form, at + 1)
    return spans


def _without_cut_escape(text: str) -> _Text:
    """A text that a length limit cut, up to the escape the cut may have gone through."""
    cut = _CUT_ESCAPE.search(text, max(0, len(text) - 64))
    return _Text(text[: cut.start()] if cut else text)


def _cut_off(searched: _Text, end: int, value: str) -> tuple[int, int] | None:
    """The end of a text, if it is the beginning of a value that a length limit cut off."""
    plain = searched.plain
    wanted = _plain(value)
    if len(wanted) < MIN_PARTIAL:
        return None
    for form, letters in filter(None, ((wanted, 0), _after_backslash(wanted))):
        head = form[: MIN_PARTIAL - max(0, letters - 1)]
        # The whole plain form can be there too: it does not show a backslash the value ends in.
        at = plain.find(head, max(0, len(plain) - len(form)))
        while at >= 0:
            if form.startswith(plain[at:]):
                origins = searched.origins
                first, last = origins.character(at)
                if not letters:
                    return first, end
                if origins.is_literal(at, letters):
                    return last - letters, end
            at = plain.find(head, at + 1)
    return None


def shortened(text: str, limit: int) -> str:
    """At most `limit` characters of a text, marked if there were more."""
    return text if len(text) <= limit else text[:limit] + CUT


def contains_value(text: str, values: list[str]) -> bool:
    """Is any whole value in `text`? The test for text that is refused, not redacted."""
    searched = _Text(text)
    return any(_spans(searched, value) for value in values if value)


def redact_text(text: str, values: list[str], *, cut: bool = False) -> str:
    """Redact literal values and their JSON string escape spellings.

    The beginning of a value at the end of the text is redacted too when a length limit ended the
    text there: it carries the mark `shortened` leaves, or the caller says so with `cut`.

    This is for accidental leaks: a server that means to hide a value can always encode it some
    other way.
    """
    present = {value for value in values if value}
    # Output is often recorded line by line, and then no line holds the whole of a private key.
    lines = {line.strip() for value in present if "\n" in value for line in value.splitlines()}
    present |= {line for line in lines if len(line) >= MIN_LINE}
    searched = _Text(text)
    spans = [span for value in present for span in _spans(searched, value)]
    if present and (cut or text.endswith(CUT)):
        kept = text.removesuffix(CUT)
        ending = _without_cut_escape(kept)
        spans += [s for value in present if (s := _cut_off(ending, len(kept), value))]
    pieces = []
    done = 0
    for start, end in sorted(spans, key=lambda span: (span[0], -span[1])):
        if start >= done:
            pieces += [text[done:start], REDACTED]
        done = max(done, end)
    return "".join([*pieces, text[done:]])


class SecretObserver:
    def __init__(self, values: dict[str, str]):
        self._values: list[tuple[str, str]] = []
        self._carry: dict[tuple[str, object | None], bytes] = {}
        self._events: set[tuple[str, str]] = set()
        self._carry_limit = 0
        for source, value in values.items():
            if not value:
                continue
            if len(json.dumps(value)) - 2 > MAX_PATTERN_BYTES:
                raise TargetError(f"environment reference {source} exceeds sentinel byte limit")
            self._values.append((source, value))
            units = len(value.encode("utf-16-be", "surrogatepass")) // 2
            self._carry_limit = max(self._carry_limit, units * _LONGEST_SPELLING - 1)

    def feed(self, channel: str, chunk: bytes, *, stream: object | None = None) -> None:
        key = (channel, stream)
        data = self._carry.get(key, b"") + chunk
        waiting = [item for item in self._values if (item[0], channel) not in self._events]
        if waiting:
            # A character split between two chunks is whole again once the next one arrives.
            text = data.decode("utf-8", "surrogateescape")
            searched = _Text(text)
            for source, value in waiting:
                if _spans(searched, value):
                    self._events.add((source, channel))
        self._carry[key] = data[-self._carry_limit :] if self._carry_limit else b""

    @property
    def events(self) -> list[dict[str, Any]]:
        return [{"source": source, "channel": channel} for source, channel in sorted(self._events)]
