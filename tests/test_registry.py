import pytest
from typer.testing import CliRunner

from falter.cli import app
from falter.findings import build_findings
from falter.models import CheckResult, Outcome, Scenario
from falter.registry import BY_ID, CHECKS, DEFAULT_REMEDIATION, spec_for


def test_check_ids_are_unique():
    assert len({spec.id for spec in CHECKS}) == len(CHECKS)


@pytest.mark.parametrize(
    "extra",
    [
        {},
        {"argument_mode": "invalid"},
        {"idempotency_key": "operation_id"},
        {"pagination": object()},
    ],
)
def test_every_profile_check_family_is_registered(extra):
    scenario = Scenario.model_construct(id="s", tool="t", arguments={}, **extra)
    assert spec_for(scenario.behavior_check_id()) is not None
    assert spec_for(scenario.output_check_id(scenario.planned_calls()[0])) is not None


def test_checks_command_lists_each_registered_line_once():
    output = CliRunner().invoke(app, ["checks"]).output.splitlines()
    assert len(output) == len({spec.listed_as for spec in CHECKS})
    assert all(line.split(": ", 1)[0] for line in output)


def _failed(check_id: str) -> CheckResult:
    return CheckResult(check_id=check_id, outcome=Outcome.FAIL, message="failed", evidence={})


def test_findings_take_severity_and_advice_from_the_registry():
    findings = build_findings(
        [_failed("SA003:s"), _failed("B002:s"), _failed("X999:s")], None, "r", "target"
    )
    assert [f["severity"] for f in findings] == ["high", "medium", "medium"]
    assert findings[0]["remediation"] == BY_ID["SA003"].remediation
    assert findings[2]["remediation"] == DEFAULT_REMEDIATION


def test_fingerprints_are_stable_and_tell_defects_apart():
    first = build_findings([_failed("B001:s")], None, "r", "target")[0]["fingerprint"]
    again = build_findings([_failed("B001:s")], None, "2026-07-28", "target")[0]["fingerprint"]
    assert first == again
    others = [
        build_findings([_failed("B001:s")], None, "r", "other-target")[0]["fingerprint"],
        build_findings([_failed("B001:t")], None, "r", "target")[0]["fingerprint"],
    ]
    assert first not in others and others[0] != others[1]
