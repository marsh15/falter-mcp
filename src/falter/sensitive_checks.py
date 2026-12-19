"""Evaluate explicitly declared sensitive-value policies from transport observations."""

from typing import Any

from falter.models import CheckResult, Outcome, Profile


def check_sensitive_policy(
    profile: Profile,
    events: list[dict[str, str]],
    *,
    scenario: str,
    completed: bool,
    endpoint: bool,
    required: bool,
) -> list[CheckResult]:
    checks = []
    selected = set(profile.sensitive_sources)
    for enabled, family, channel in (
        (profile.forbid_secret_output, "SA003", "stdout"),
        (profile.forbid_secret_logs, "OP001", "stderr"),
    ):
        if not enabled:
            continue
        leaked = [
            event for event in events if event["source"] in selected and event["channel"] == channel
        ]
        if leaked:
            outcome, message = (
                Outcome.FAIL,
                "An explicitly forbidden sensitive sentinel was emitted",
            )
        elif endpoint and channel == "stderr":
            outcome, message = Outcome.UNSUPPORTED, "Endpoint server logs are not observable"
        elif completed:
            outcome, message = Outcome.PASS, "Declared sentinels were absent from captured output"
        else:
            outcome, message = (
                Outcome.INCONCLUSIVE,
                "Operation did not complete; absence is unproven",
            )
        evidence: dict[str, Any] = {
            "scenario": scenario,
            "expected": "No declared sensitive sentinel in this channel",
            "observed": leaked,
            "sources": sorted(selected),
            "channel": channel,
        }
        checks.append(
            CheckResult(
                check_id=f"{family}:{scenario}",
                outcome=outcome,
                required=required,
                message=message,
                evidence=evidence,
                rule_basis="deployment_policy",
            )
        )
    return checks
