"""Checks on the shape of raw results, for rules the SDK would otherwise paper over.

The SDK parses results into models and fills in anything a server left out, so a server that
omits a required field looks fine through it. These checks read the raw messages instead.
See docs/spec-notes.md for the exact spec wording each one rests on.
"""

import json
import math
import re
from collections.abc import Iterable
from typing import Any

from falter.models import CheckResult, Outcome

MODERN = "2026-07-28"
RESULT_TYPES = {"complete", "input_required"}
CACHE_SCOPES = {"public", "private"}
_NAME = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")


def _kind(result: dict[str, Any]) -> str:
    if "tools" in result:
        return "tools/list"
    if "supportedVersions" in result:
        return "discover"
    if "protocolVersion" in result and "capabilities" in result:
        return "initialize"
    if (
        result.get("resultType") == "input_required"
        or {"content", "structuredContent", "isError"} & result.keys()
    ):
        return "tools/call"
    return "other"


def _plain(value: Any) -> Any:
    return (
        value
        if value is None or isinstance(value, str | int | float | bool)
        else type(value).__name__
    )


def summarize_results(messages: Iterable[str]) -> list[dict[str, Any]]:
    """Reduce each raw JSON-RPC result to the few fields these checks need."""
    summary = []
    for raw in messages:
        try:
            document = json.loads(raw)
        except (ValueError, RecursionError):
            continue
        result = document.get("result") if isinstance(document, dict) else None
        if not isinstance(result, dict):
            continue
        summary.append(
            {
                "kind": _kind(result),
                "has_result_type": "resultType" in result,
                "resultType": _plain(result.get("resultType")),
                "has_ttl": "ttlMs" in result,
                "ttlMs": _plain(result.get("ttlMs")),
                "has_scope": "cacheScope" in result,
                "cacheScope": _plain(result.get("cacheScope")),
            }
        )
    return summary


def _check(check_id: str, passed: bool, message: str, **evidence: Any) -> CheckResult:
    result = CheckResult(
        check_id=check_id,
        outcome=Outcome.PASS if passed else Outcome.FAIL,
        message=message,
        evidence=evidence,
    )
    result.rule_basis = "protocol_requirement"
    return result


def _valid_ttl(value: Any) -> bool:
    if isinstance(value, float):
        return math.isfinite(value) and value >= 0
    # An integer is always finite, and one too large for a float cannot be passed to isfinite.
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def protocol_checks(
    negotiated: str | None, wire: list[dict[str, Any]], suffix: str = ""
) -> list[CheckResult]:
    """P003 and P004, for the modern revision only, from results actually received."""
    if negotiated != MODERN:
        return []
    results: list[CheckResult] = []
    listing = [item for item in wire if item["kind"] == "tools/list"]
    seen = [*listing, *(item for item in wire if item["kind"] == "tools/call")]
    if seen:
        bad = [
            item
            for item in seen
            if not item["has_result_type"] or item["resultType"] not in RESULT_TYPES
        ]
        results.append(
            _check(
                f"P003{suffix}",
                not bad,
                "Every result carried a valid resultType"
                if not bad
                else "A result omitted resultType or gave an unknown one",
                expected='resultType "complete" or "input_required" on every result',
                observed=[{"kind": b["kind"], "resultType": b["resultType"]} for b in bad[:5]],
                results_seen=len(seen),
            )
        )
    if listing:
        bad = [
            item
            for item in listing
            if not (item["has_ttl"] and _valid_ttl(item["ttlMs"]))
            or item["cacheScope"] not in CACHE_SCOPES
        ]
        results.append(
            _check(
                f"P004{suffix}",
                not bad,
                "Tool listings carried ttlMs and cacheScope"
                if not bad
                else "A tool listing omitted or misused ttlMs or cacheScope",
                expected='ttlMs a non-negative number and cacheScope "public" or "private"',
                observed=[{"ttlMs": b["ttlMs"], "cacheScope": b["cacheScope"]} for b in bad[:5]],
                listings_seen=len(listing),
            )
        )
    return results


METHOD_NOT_FOUND = -32601


def unknown_method_check(probe: dict[str, Any] | None) -> CheckResult | None:
    """P005: a request for a method that does not exist must be answered with an error.

    MCP requires JSON-RPC 2.0 messages, and JSON-RPC 2.0 defines -32601 as "method not
    found". Only the clear violations fail: a success result for a method nobody implements,
    or a reply that is neither a result nor a well-formed error. An error with another code is
    an advisory, because the Python SDK before 2.0 itself answers -32602 ("Invalid request
    parameters"), so most servers built on it would fail for something their authors cannot
    fix without upgrading, and a client still learns the request was refused. No answer at all
    is also only an advisory: it may be slowness, and a silent server is caught by B005.
    """
    if probe is None:
        return None
    reply = probe.get("reply")
    base = {
        "method": probe.get("method"),
        "reply": reply,
        "basis": "MCP requires JSON-RPC 2.0, which defines -32601 as method not found",
    }

    def advisory(message: str) -> CheckResult:
        return CheckResult(
            check_id="P005",
            outcome=Outcome.ADVISORY,
            required=False,
            message=message,
            rule_basis="protocol_requirement",
            evidence=base,
        )

    if reply is None:
        return advisory("The server did not answer a request for an unknown method")
    error = reply.get("error")
    well_formed = (
        isinstance(error, dict)
        and isinstance(error.get("code"), int)
        and not isinstance(error.get("code"), bool)
        and "result" not in reply
    )
    if well_formed and error["code"] == METHOD_NOT_FOUND:
        return _check(
            "P005",
            True,
            "An unknown method was answered with error -32601",
            expected=f"an error response with code {METHOD_NOT_FOUND}",
            observed={"error_code": METHOD_NOT_FOUND},
            **base,
        )
    if well_formed:
        return advisory(
            f"An unknown method was refused with error {error['code']}, not -32601 "
            "(method not found)"
        )
    return _check(
        "P005",
        False,
        "An unknown method was not refused with a JSON-RPC error",
        expected=f"an error response with code {METHOD_NOT_FOUND}",
        observed={"has_result": "result" in reply, "error": error},
        **base,
    )


def name_problems(tools: list[dict[str, Any]]) -> dict[str, list[str]]:
    """Tool names that break the spec's SHOULD rules: length, characters, uniqueness."""
    problems: dict[str, list[str]] = {}
    seen: set[str] = set()
    for tool in tools:
        name = tool.get("name")
        issues = []
        if not isinstance(name, str) or not _NAME.fullmatch(name):
            issues.append("length or characters")
        if isinstance(name, str) and name in seen:
            issues.append("duplicate")
        if isinstance(name, str):
            seen.add(name)
        if issues:
            problems[str(name)] = issues
    return problems
