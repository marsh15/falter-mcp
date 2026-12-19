"""Decide B001, B002, B003 and SC003 from data the executor already collected."""

from typing import Any

from falter.models import CheckResult, Outcome, Scenario, ScenarioCall
from falter.observations import json_equal
from falter.pagination import observe_pagination

FixtureState = tuple[bool, Any, Any]


def evaluate_behavior(
    check_id: str,
    scenario: Scenario,
    calls: list[ScenarioCall],
    arguments: list[dict[str, Any]],
    responses: list[tuple[ScenarioCall, dict[str, Any]]],
    fixture_state: FixtureState,
) -> CheckResult:
    """Judge one scenario from its responses and the fixture state observed after cleanup."""
    state_ok, expected, observed = fixture_state
    response = responses[-1][1]
    if scenario.pagination is not None:
        page_ok, page_expected, page_actual = observe_pagination(
            scenario.pagination, arguments, [item for _, item in responses]
        )
        state_ok = state_ok and page_ok
        expected = {"fixture": expected, "pagination": page_expected}
        observed = {"fixture": observed, "pagination": page_actual}
    if scenario.expected_results:
        actual_results = {
            call.id: item["structuredContent"]
            for call, item in responses
            if call.id in scenario.expected_results and "structuredContent" in item
        }
        state_ok = state_ok and json_equal(actual_results, scenario.expected_results)
        expected = {"fixture": expected, "structured_results": scenario.expected_results}
        observed = {"fixture": observed, "structured_results": actual_results}
    rejected = bool(response.get("isError", False))
    response_ok = (
        rejected
        if scenario.argument_mode == "invalid"
        else len(responses) == len(calls)
        and all(not item.get("isError", False) for _, item in responses)
    )
    if scenario.idempotency_key and scenario.allow_repeat_rejection:
        response_ok = len(responses) == 2 and not responses[0][1].get("isError", False)
    passed = state_ok and response_ok
    invalid = scenario.argument_mode == "invalid"
    if passed:
        message = (
            "Invalid input rejected without prohibited fixture changes"
            if invalid
            else "Declared postconditions satisfied"
        )
    else:
        message = (
            "Invalid input accepted or prohibited fixture changes observed"
            if invalid
            else "Declared operation or postconditions violated"
        )
    check = CheckResult(
        check_id=check_id,
        outcome=Outcome.PASS if passed else Outcome.FAIL,
        message=message,
        evidence={
            "expected": expected,
            "observed": observed,
            "response": response,
            "tool": scenario.tool,
            "scenario": scenario.id,
            "input_mode": scenario.argument_mode,
            "expected_rejection": invalid,
            "observed_rejection": rejected,
            "replay": "replay.json",
        },
    )
    if invalid:
        check.rule_basis = "protocol_requirement"
    if scenario.pagination is not None and responses[0][1].get("isError", False):
        check.outcome = Outcome.INCONCLUSIVE
        check.message = "Pagination requires a successful initial page"
    if scenario.follow_up_calls:
        if scenario.idempotency_key is None:
            check.evidence["tool"] = None
        check.evidence["tools"] = [call.tool for call in calls]
        check.evidence["calls"] = [
            {"id": call.id, "tool": call.tool, "response": item} for call, item in responses
        ]
        check.evidence["planned_calls"] = len(calls)
    if scenario.idempotency_key is not None:
        check.evidence["repeat_rejection_allowed"] = scenario.allow_repeat_rejection
        if scenario.allow_repeat_rejection:
            check.evidence["expected_rejection"] = None
        if len(responses) != 2 or responses[0][1].get("isError", False):
            check.outcome = Outcome.INCONCLUSIVE
            check.message = (
                "Idempotency requires a successful initial operation and an observed repeated call"
            )
        check.evidence["operation_identity"] = {
            "parameter": scenario.idempotency_key,
            "value": arguments[0][scenario.idempotency_key],
        }
    return check
