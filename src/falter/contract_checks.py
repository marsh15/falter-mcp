"""Bounded checks for tool inputs and declared structured outputs."""

from typing import Any

from falter.models import Budgets, CheckResult, Outcome
from falter.schema import inspect_schema, validate_instance


def _options(budgets: Budgets) -> dict[str, Any]:
    return {
        "timeout_seconds": budgets.schema_seconds,
        "max_bytes": budgets.schema_bytes,
        "max_depth": budgets.schema_depth,
    }


def validate_arguments(
    tool: dict[str, Any],
    args: dict[str, Any],
    check_id: str,
    budgets: Budgets,
    argument_mode: str = "valid",
    resources: dict[str, dict[str, Any] | bool] | None = None,
) -> CheckResult:
    """Block an operation when its input contract cannot be established."""
    schema = tool.get("inputSchema")
    if not isinstance(schema, dict):
        return CheckResult(
            check_id=check_id,
            outcome=Outcome.BLOCKED,
            message="Tool input schema is missing or invalid",
            rule_basis="declared_contract",
            evidence={"tool": tool.get("name"), "phase": "schema", "underlying_outcome": "fail"},
        )
    result = validate_instance(
        schema,
        args,
        check_id,
        **_options(budgets),
        max_instance_bytes=budgets.message_bytes,
        resources=resources,
    )
    result.evidence["tool"] = tool.get("name")
    result.rule_basis = "declared_contract"
    if argument_mode == "invalid":
        if result.outcome == Outcome.FAIL and result.evidence.get("phase") == "instance":
            result.evidence["underlying_outcome"] = "fail"
            result.outcome = Outcome.PASS
            result.evidence["result"] = "pass"
            result.message = "Configured negative input independently violates its schema"
            return result
        result.evidence["underlying_outcome"] = result.outcome.value
        result.outcome = Outcome.BLOCKED
        result.evidence["result"] = "blocked"
        result.message = "Negative input was not independently established as invalid"
        return result
    if result.outcome != Outcome.PASS:
        result.evidence["underlying_outcome"] = result.outcome.value
        result.outcome = Outcome.BLOCKED
        result.evidence["result"] = result.outcome.value
        result.message = f"Tool input contract could not be established: {result.message}"
    return result


def check_output(
    tool: dict[str, Any],
    response: dict[str, Any],
    check_id: str,
    budgets: Budgets,
    resources: dict[str, dict[str, Any] | bool] | None = None,
) -> CheckResult:
    """Evaluate a successful tool's structured output when a schema is declared."""
    schema = tool.get("outputSchema")
    if schema is None or response.get("isError", False):
        return CheckResult(
            check_id=check_id,
            outcome=Outcome.NOT_APPLICABLE,
            required=False,
            message="No successful structured output contract to check",
            rule_basis="protocol_requirement",
            evidence={"tool": tool.get("name")},
        )
    if not isinstance(schema, dict):
        return CheckResult(
            check_id=check_id,
            outcome=Outcome.INCONCLUSIVE,
            message="Advertised output schema is invalid",
            rule_basis="protocol_requirement",
            evidence={"tool": tool.get("name"), "phase": "schema"},
        )
    if "structuredContent" not in response:
        result = inspect_schema(schema, check_id, **_options(budgets), resources=resources)
        result.evidence.update({"tool": tool.get("name"), "phase": "schema"})
        if result.outcome == Outcome.PASS:
            result.outcome = Outcome.FAIL
            result.evidence["result"] = result.outcome.value
            result.message = "Successful tool result omitted required structuredContent"
            result.evidence.update({"phase": "instance", "expected": schema, "observed": None})
        elif result.outcome == Outcome.FAIL:
            result.evidence["underlying_outcome"] = result.outcome.value
            result.outcome = Outcome.INCONCLUSIVE
            result.evidence["result"] = result.outcome.value
        return result
    result = validate_instance(
        schema,
        response["structuredContent"],
        check_id,
        **_options(budgets),
        max_instance_bytes=budgets.message_bytes,
        resources=resources,
    )
    result.evidence["tool"] = tool.get("name")
    if result.evidence.get("phase") == "instance" and result.outcome in {
        Outcome.PASS,
        Outcome.FAIL,
    }:
        result.evidence["diagnostic"] = result.evidence.get("observed")
        result.evidence["expected"] = schema
        result.evidence["observed"] = response["structuredContent"]
    if result.outcome == Outcome.FAIL and result.evidence.get("phase") == "schema":
        result.evidence["underlying_outcome"] = result.outcome.value
        result.outcome = Outcome.INCONCLUSIVE
        result.evidence["result"] = result.outcome.value
    return result
