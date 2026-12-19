from falter.behavior_checks import evaluate_behavior
from falter.models import Outcome, Scenario, ScenarioCall

OK = {"content": [], "isError": False}
REJECTED = {"content": [], "isError": True}


def scenario(**fields):
    base = {"id": "s", "tool": "act", "arguments": {}, "expected_files": {"a": "1"}}
    return Scenario.model_validate({**base, **fields})


def run(item, responses, state=(True, {"a": "1"}, {"a": "1"}), arguments=None):
    calls = item.planned_calls()
    arguments = arguments or [call.arguments for call in calls]
    pairs = list(zip(calls, responses, strict=False))
    return evaluate_behavior(f"B001:{item.id}", item, calls, arguments, pairs, state)


def test_declared_state_and_successful_call_pass():
    check = run(scenario(), [OK])
    assert check.outcome == Outcome.PASS
    assert check.evidence["observed_rejection"] is False


def test_state_that_differs_from_the_declaration_fails():
    check = run(scenario(), [OK], state=(False, {"a": "1"}, {"a": "2"}))
    assert check.outcome == Outcome.FAIL
    assert check.evidence["observed"] == {"a": "2"}


def test_invalid_input_must_be_rejected():
    item = scenario(argument_mode="invalid", expected_files={"a": None})
    assert run(item, [REJECTED], state=(True, {}, {})).outcome == Outcome.PASS
    accepted = run(item, [OK], state=(True, {}, {}))
    assert accepted.outcome == Outcome.FAIL
    assert accepted.rule_basis == "protocol_requirement"


def test_idempotency_needs_a_successful_first_call_and_an_observed_repeat():
    item = scenario(
        arguments={"key": "k"},
        idempotency_key="key",
        follow_up_calls=[ScenarioCall(id="repeat", tool="act", arguments={"key": "k"})],
    )
    assert run(item, [OK, OK]).outcome == Outcome.PASS
    assert run(item, [OK]).outcome == Outcome.INCONCLUSIVE
    assert run(item, [REJECTED]).outcome == Outcome.INCONCLUSIVE
    check = run(item, [OK, OK])
    assert check.evidence["operation_identity"] == {"parameter": "key", "value": "k"}


def test_repeat_rejection_is_allowed_only_when_declared():
    follow_up = [ScenarioCall(id="repeat", tool="act", arguments={"key": "k"})]
    strict = scenario(arguments={"key": "k"}, idempotency_key="key", follow_up_calls=follow_up)
    allowed = scenario(
        arguments={"key": "k"},
        idempotency_key="key",
        follow_up_calls=follow_up,
        allow_repeat_rejection=True,
    )
    assert run(strict, [OK, REJECTED]).outcome == Outcome.FAIL
    assert run(allowed, [OK, REJECTED]).outcome == Outcome.PASS


def test_pagination_needs_a_successful_first_page():
    item = scenario(
        expected_files={},
        expected_json_files={"state.json": {"records": []}},
        follow_up_calls=[ScenarioCall(id="next", tool="act", arguments={"cursor": "1"})],
        pagination={
            "cursor_argument": "cursor",
            "items_field": "items",
            "next_cursor_field": "next",
            "expected_items": [],
        },
    )
    check = run(item, [REJECTED], state=(True, {}, {}), arguments=[{}, {"cursor": "1"}])
    assert check.outcome == Outcome.INCONCLUSIVE
