"""Shorten what a server said, so that a run too large for its bundle keeps its verdicts.

This runs after redaction: a cut can then not leave part of a secret behind.
"""

import json
from typing import Any

from falter.secret_observer import CUT

# Values above each size are shortened in turn, until the bundle fits.
STEPS = (256 * 1024, 64 * 1024, 16 * 1024, 4 * 1024, 1024)
MAX_DEPTH = 64
# However many entries an object has, each may take this much while there is room.
_MIN_SHARE = 64
_MARK = CUT.strip()
# What `repro` takes from a stored tool besides its calls, to make them and to judge the replies.
_REPEATED = ("tool", "fs_root", "canary", "credentials")


def is_larger(value: Any, limit: int) -> bool:
    """Is a value certain to need more than `limit` bytes as JSON? Stops as soon as it is.

    One large object can be part of a value thousands of times. That takes no memory until it is
    written out, so this asks without writing it out.
    """
    least = 0
    stack = [value]
    while stack and least <= limit:
        item = stack.pop()
        if isinstance(item, str):
            least += len(item) + 2
        elif isinstance(item, dict):
            least += 2 + sum(len(str(key)) + 3 for key in item)
            stack.extend(item.values())
        elif isinstance(item, list):
            least += 2
            stack.extend(item)
        else:
            # An integer can have thousands of digits: at least 3 for every 10 bits.
            least += max(1, item.bit_length() * 3 // 10) if isinstance(item, int) else 1
    return least > limit


def _rank(value: Any) -> int:
    """Small things first: flags and names say more about an answer than its largest text."""
    if isinstance(value, str):
        return len(value)
    return 2**62 if isinstance(value, dict | list) else 0


def _cut(value: Any, room: int, depth: int) -> tuple[Any, int]:
    """A copy of about `room` characters at most, and how many it takes."""
    if isinstance(value, dict | list) and depth >= MAX_DEPTH:
        return _MARK, len(_MARK) + 2
    if isinstance(value, dict):
        kept: dict[str, Any] = {}
        used, waiting = 2, len(value)
        for key in sorted(value, key=lambda key: _rank(value[key])):
            share = max((room - used) // waiting, _MIN_SHARE)
            waiting -= 1
            name = len(str(key)) + 4
            if used + name < room and name <= share:
                kept[key], size = _cut(value[key], share - name, depth + 1)
                used += name + size
        return {key: kept[key] for key in value if key in kept}, used
    if isinstance(value, list):
        items: list[Any] = []
        used = 2
        for item in value:
            if used >= room:
                break
            part, size = _cut(item, room - used, depth + 1)
            if items and isinstance(part, dict) and len(part) < len(item):
                # Half a record is worse than none: what reads it expects all of its fields.
                break
            items.append(part)
            used += size + 2
        return items, used
    room = max(room, _MIN_SHARE)
    if isinstance(value, str):
        # Measured without its escapes, which would mean writing out every long text of the run.
        # If they make too much of a difference, the next step cuts it shorter.
        text = value if len(value) + 2 <= room else value[:room] + CUT
        return text, len(text) + 2
    size = len(json.dumps(value))
    return (value, size) if size <= room else (_MARK, len(_MARK) + 2)


def shorten(value: Any, limit: int) -> Any:
    """The value itself if it takes about `limit` bytes at most, or else as much of it as does.

    Long texts are cut and marked, and the last items of a long list and the largest entries of an
    object are left out.
    """
    return _cut(value, limit, 0)[0] if is_larger(value, limit) else value


def _row(row: dict[str, Any], limit: int, *whole: str) -> dict[str, Any]:
    return {key: item if key in whole else shorten(item, limit) for key, item in row.items()}


def _check(check: dict[str, Any], limit: int) -> dict[str, Any]:
    if "evidence" not in check:
        return check
    return {**check, "evidence": _row(check["evidence"], limit)}


def shortened_result(result: dict[str, Any], limit: int) -> dict[str, Any]:
    """A result whose evidence is shortened. Every verdict and what it is about stays."""
    short = {**result, "shortened_over_bytes": limit}
    for key in {"checks", "unconfirmed"} & result.keys():
        short[key] = [_check(item, limit) for item in result[key]]
    if "findings" in result:
        short["findings"] = [
            {**item, **_row({k: item[k] for k in ("expected", "observed") if k in item}, limit)}
            for item in result["findings"]
        ]
    if "evidence" in result:
        short["evidence"] = [_row(item, limit) for item in result["evidence"]]
    return short


def shortened_trace(trace: dict[str, Any], limit: int, repeated: bool) -> dict[str, Any]:
    """A trace whose observations are shortened, and if `repeated` is set also what `repro` needs.

    A tool that lost some of that says so. Its calls are then not the calls that were made, or its
    replies would be judged by part of its schema, and a server that is still wrong looks fixed.
    """

    def case(item: dict[str, Any]) -> dict[str, Any]:
        return {
            key: [shorten(row, limit) for row in value]
            if isinstance(value, list)
            else _check(value, limit)
            if key in ("gate", "error") and isinstance(value, dict)
            else shorten(value, limit)
            for key, value in item.items()
        }

    def tool(item: dict[str, Any]) -> dict[str, Any]:
        kept_tool, kept_probe = ((), ()) if repeated else (_REPEATED, ("arguments",))
        new = _row(item, limit, "name", "probes", *kept_tool)
        new["probes"] = [_row(probe, limit, *kept_probe) for probe in item["probes"]]
        if any(new[key] is not item[key] for key in _REPEATED if key in item) or any(
            after["arguments"] is not before["arguments"]
            for after, before in zip(new["probes"], item["probes"], strict=True)
        ):
            new["not_repeatable"] = True
        return new

    short = {**trace, "shortened_over_bytes": limit}
    if "cases" in trace:
        short["cases"] = [case(item) for item in trace["cases"]]
    if "tools" in trace:
        short["tools"] = [tool(item) for item in trace["tools"]]
    if "reruns" in trace:
        short["reruns"] = {
            name: [tool(run) for run in runs] for name, runs in trace["reruns"].items()
        }
    return short
