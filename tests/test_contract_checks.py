from falter.contract_checks import check_output, validate_arguments
from falter.models import Budgets, Outcome

BUDGETS = Budgets(schema_seconds=3)
TOOL = {
    "name": "example",
    "inputSchema": {"type": "object", "required": ["name"]},
    "outputSchema": {"type": "object", "required": ["value"]},
}


def test_input_precondition_blocks_invalid_arguments() -> None:
    passed = validate_arguments(TOOL, {"name": "ok"}, "B001", BUDGETS)
    blocked = validate_arguments(TOOL, {}, "B001", BUDGETS)
    assert passed.outcome == Outcome.PASS
    assert blocked.outcome == Outcome.BLOCKED
    assert blocked.rule_basis == "declared_contract"
    assert blocked.evidence["phase"] == "instance"
    assert blocked.evidence["underlying_outcome"] == "fail"
    assert blocked.evidence["result"] == "blocked"


def test_invalid_input_schema_blocks() -> None:
    tool = {**TOOL, "inputSchema": {"type": "wrong"}}
    result = validate_arguments(tool, {}, "B001", BUDGETS)
    assert result.outcome == Outcome.BLOCKED
    assert result.evidence["phase"] == "schema"


def test_output_contract_valid_and_invalid() -> None:
    valid = check_output(TOOL, {"structuredContent": {"value": 1}}, "SC002", BUDGETS)
    invalid = check_output(TOOL, {"structuredContent": {}}, "SC002", BUDGETS)
    assert valid.outcome == Outcome.PASS
    assert invalid.outcome == Outcome.FAIL
    assert invalid.evidence["phase"] == "instance"
    assert invalid.rule_basis == "protocol_requirement"


def test_missing_output_and_error_response() -> None:
    missing = check_output(TOOL, {"content": []}, "SC002", BUDGETS)
    error = check_output(TOOL, {"content": [], "isError": True}, "SC002", BUDGETS)
    absent = check_output({"name": "example"}, {}, "SC002", BUDGETS)
    assert missing.outcome == Outcome.FAIL
    assert missing.evidence["result"] == "fail"
    assert error.outcome == absent.outcome == Outcome.NOT_APPLICABLE
    assert not error.required and not absent.required


def test_invalid_or_unsupported_schema_is_not_output_defect() -> None:
    invalid_tool = {**TOOL, "outputSchema": {"type": "wrong"}}
    external_tool = {**TOOL, "outputSchema": {"$ref": "https://example.com/schema"}}
    for response in ({}, {"structuredContent": {}}):
        invalid = check_output(invalid_tool, response, "SC002", BUDGETS)
        external = check_output(external_tool, response, "SC002", BUDGETS)
        assert invalid.outcome == Outcome.INCONCLUSIVE
        assert invalid.evidence["phase"] == "schema"
        assert invalid.evidence["result"] == "inconclusive"
        assert invalid.evidence["underlying_outcome"] == "fail"
        assert external.outcome == Outcome.UNSUPPORTED
