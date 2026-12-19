"""Turn a stored result into findings plus coverage, a badge and SARIF. No single score.

A scorecard shows what was found, how serious it was, what kind of claim each finding is
(spec, declared contract or policy), how many checks reached a verdict, and how much of the
server was reached. It never ranks servers. See docs/adr/0004-no-single-score.md.
"""

import re
from collections import Counter
from typing import Any

from falter import __version__
from falter.registry import CHECKS, spec_for

_VERDICT = {"pass": "passed", "fail": "failed"}
_INCOMPLETE = {"blocked", "inconclusive", "harness_error", "unsupported"}
_LEVEL = {"high": "error", "medium": "warning", "low": "note"}
SARIF_SCHEMA = "https://json.schemastore.org/sarif-2.1.0.json"


def _family(check_id: str) -> str:
    match = re.match(r"[A-Z]+", check_id)
    return match.group(0) if match else "?"


def _class_of(check_id: str) -> str:
    spec = spec_for(check_id)
    return spec.cls if spec else "unclassified"


def build_scorecard(result: dict[str, Any]) -> dict[str, Any]:
    families: dict[str, Counter[str]] = {}
    totals: Counter[str] = Counter()
    for check in result["checks"]:
        outcome = check["outcome"]
        if outcome == "advisory":
            bucket = "advisory"
        elif outcome == "not_applicable":
            bucket = "not_applicable"
        elif outcome in _VERDICT:
            bucket = _VERDICT[outcome]
        elif outcome in _INCOMPLETE:
            bucket = "incomplete"
        else:
            bucket = "incomplete"
        families.setdefault(_family(check["check_id"]), Counter())[bucket] += 1
        totals[bucket] += 1
    findings = result.get("findings", [])
    severity = Counter(item.get("severity", "medium") for item in findings)
    by_class = Counter(_class_of(item["check_id"]) for item in findings)
    reached = totals["passed"] + totals["failed"]
    applicable = reached + totals["incomplete"]
    coverage = result.get("coverage")
    unconfirmed = result.get("unconfirmed", [])
    return {
        "schema_version": "1",
        "tool": {"name": "falter", "version": __version__},
        "subject": {
            "target_identity": result["target_identity"],
            "scope": result["scope"],
            "negotiated_revisions": result.get("negotiated_revisions", []),
            "check_scope": result.get("check_scope", []),
        },
        "checks": {
            "applicable": applicable,
            "reached_verdict": reached,
            "passed": totals["passed"],
            "failed": totals["failed"],
            "incomplete": totals["incomplete"],
            "not_applicable": totals["not_applicable"],
            "advisory": totals["advisory"],
        },
        "families": {name: dict(count) for name, count in sorted(families.items())},
        "findings": {
            "total": len(findings),
            "by_severity": {key: severity.get(key, 0) for key in ("high", "medium", "low")},
            "by_class": dict(sorted(by_class.items())),
            "items": [
                {
                    "fingerprint": item.get("fingerprint"),
                    "check_id": item["check_id"],
                    "severity": item.get("severity"),
                    "class": _class_of(item["check_id"]),
                    "tool": item.get("tool"),
                }
                for item in findings
            ],
        },
        "unconfirmed": len(unconfirmed),
        "coverage": (
            {key: coverage[key] for key in ("tools_total", "tools_probed", "tools_succeeded")}
            if coverage
            else None
        ),
        "statement": _statement(len(findings), reached, coverage),
    }


def _statement(findings: int, reached: int, coverage: dict[str, Any] | None) -> str:
    if findings:
        text = f"{findings} finding(s) from {reached} checks that reached a verdict."
    elif reached:
        text = "No issue found by these checks. This is not a claim that the server is secure."
    else:
        text = "No check reached a verdict, so nothing can be said about this server."
    if coverage:
        text += f" {coverage['tools_probed']} of {coverage['tools_total']} tools were probed."
    return text


def badge(card: dict[str, Any]) -> dict[str, Any]:
    """A shields.io endpoint document: findings and checks, never a score."""
    by_severity = card["findings"]["by_severity"]
    checks = card["checks"]
    message = (
        f"{by_severity['high']} high · {by_severity['medium']} medium · "
        f"{checks['reached_verdict']}/{checks['applicable']} checks"
    )
    if by_severity["high"]:
        color = "red"
    elif by_severity["medium"]:
        color = "orange"
    elif card["findings"]["total"] or checks["incomplete"] or card["unconfirmed"]:
        color = "yellow"
    elif checks["reached_verdict"]:
        color = "brightgreen"
    else:
        color = "lightgrey"
    return {"schemaVersion": 1, "label": "falter", "message": message, "color": color}


def sarif(result: dict[str, Any], artifact: str = "falter-target.json") -> dict[str, Any]:
    """SARIF 2.1.0 for GitHub code scanning. Findings have no source line, so each points at
    the configuration file that was scanned and names the tool as a logical location."""
    card = build_scorecard(result)
    findings = result.get("findings", [])
    families = {item["check_id"].split(":", 1)[0] for item in findings}
    rules = [
        {
            "id": spec.id,
            "name": spec.id,
            "shortDescription": {"text": spec.title},
            "help": {"text": spec.remediation},
            "properties": {"class": spec.cls},
        }
        for spec in CHECKS
        if spec.id in families
    ]
    results = []
    for item in findings:
        family = item["check_id"].split(":", 1)[0]
        text = f"{item['check_id']}: {item.get('remediation', '')}".strip()
        results.append(
            {
                "ruleId": family,
                "level": _LEVEL.get(item.get("severity", "medium"), "warning"),
                "message": {"text": text},
                "partialFingerprints": {"falterFingerprint/v1": item.get("fingerprint") or ""},
                "locations": [
                    {
                        "physicalLocation": {
                            "artifactLocation": {"uri": artifact},
                            "region": {"startLine": 1},
                        },
                        **(
                            {"logicalLocations": [{"name": item["tool"], "kind": "function"}]}
                            if item.get("tool")
                            else {}
                        ),
                    }
                ],
                "properties": {"class": _class_of(item["check_id"])},
            }
        )
    return {
        "$schema": SARIF_SCHEMA,
        "version": "2.1.0",
        "runs": [
            {
                "tool": {"driver": {"name": "falter", "version": __version__, "rules": rules}},
                "results": results,
                "properties": {
                    "checks": card["checks"],
                    "coverage": card["coverage"],
                    "unconfirmed": card["unconfirmed"],
                    "statement": card["statement"],
                },
            }
        ],
    }
