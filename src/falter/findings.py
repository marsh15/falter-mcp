"""Translate confirmed check failures into reviewable findings."""

import hashlib
from typing import Any

from falter.models import CheckResult, Outcome, Profile
from falter.registry import DEFAULT_REMEDIATION, spec_for


def fingerprint(target_identity: str, check_id: str, tool: str | None) -> str:
    """A stable ID for one defect: the same target, check and tool always give the same value."""
    parts = (target_identity, check_id, tool or "")
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()


def build_findings(
    checks: list[CheckResult], profile: Profile | None, revision: str, target_identity: str
) -> list[dict[str, Any]]:
    findings = []
    for index, check in enumerate(checks):
        if check.outcome != Outcome.FAIL:
            continue
        spec = spec_for(check.check_id)
        source = (
            f"https://modelcontextprotocol.io/specification/{revision}/server/tools"
            if check.rule_basis == "protocol_requirement"
            else f"profile:{profile.id}@{profile.version}"
            if profile
            else None
        )
        findings.append(
            {
                "fingerprint": fingerprint(
                    target_identity, check.check_id, check.evidence.get("tool")
                ),
                "check_id": check.check_id,
                "check_version": spec.version if spec else "1",
                "tool": check.evidence.get("tool"),
                "scenario": check.evidence.get("scenario"),
                "rule_basis": check.rule_basis,
                "rule_source": source,
                "severity": spec.severity if spec else "medium",
                "confidence": "confirmed",
                "expected": check.evidence.get("expected"),
                "observed": check.evidence.get("observed", check.message),
                "evidence_reference": f"result.json#/checks/{index}",
                "reproduction": "replay.json",
                "remediation": spec.remediation if spec else DEFAULT_REMEDIATION,
            }
        )
    return findings
