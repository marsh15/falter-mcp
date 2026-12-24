"""Turn what the executor recorded for one case into check results."""

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any

from falter.behavior_checks import evaluate_behavior
from falter.contract_checks import check_output
from falter.errors import describe
from falter.hygiene import find_hidden
from falter.models import (
    Budgets,
    CheckResult,
    Outcome,
    Scenario,
    TargetConfig,
)
from falter.schema import inspect_schema
from falter.wire import name_problems, protocol_checks, unknown_method_check


@dataclass
class CaseTrace:
    """Everything one case observed, in a form that can be stored and judged again."""

    scenario: str | None
    check_id: str
    session_completed: bool = False
    initialized: dict[str, Any] | None = None
    tools: list[dict[str, Any]] = field(default_factory=list)
    # Approved calls with their concrete arguments, in the order they were planned.
    calls: list[dict[str, Any]] = field(default_factory=list)
    responses: list[dict[str, Any]] = field(default_factory=list)
    # [matches, expected, observed] read from the fixtures after the target stopped.
    fixture_state: list[Any] | None = None
    # A check decided before any tool was called (unknown tool, rejected input).
    gate: dict[str, Any] | None = None
    # The check recorded when execution stopped early.
    error: dict[str, Any] | None = None
    # Lines the server wrote to stdout that were not protocol messages (a short sample).
    stdout_noise: list[str] = field(default_factory=list)
    # The shape of each raw result received, for checks the SDK would paper over.
    wire_results: list[dict[str, Any]] = field(default_factory=list)
    # Set when the SDK refused a tool listing the server did send: its first error line.
    listing_refused: str | None = None
    # How the server answered a request for an unknown method: {"method": ..., "reply": ...}.
    unknown_method: dict[str, Any] | None = None


@dataclass
class Cursor:
    """Names the check being worked on, so an early stop can be attributed to it."""

    check_id: str


def make_check(check_id: str, outcome: Outcome, message: str, **evidence: Any) -> CheckResult:
    return CheckResult(check_id=check_id, outcome=outcome, message=message, evidence=evidence)


def inconclusive_check(check_id: str, exc: BaseException) -> CheckResult:
    """An expected stop (target, budget, OS or input trouble) proves nothing either way."""
    return make_check(
        check_id,
        Outcome.INCONCLUSIVE,
        f"Execution did not establish a verdict: {type(exc).__name__}: {describe(exc)}",
    )


def harness_check(check_id: str, exc: BaseException) -> CheckResult:
    return make_check(
        check_id, Outcome.HARNESS_ERROR, f"Falter failed: {type(exc).__name__}: {describe(exc)}"
    )


def validation_budget(budgets: Budgets, deadline: float) -> Budgets:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("scenario deadline exceeded during schema validation")
    return budgets.model_copy(update={"schema_seconds": min(budgets.schema_seconds, remaining)})


def negotiated_era(trace: CaseTrace, target: TargetConfig) -> str | None:
    """The era the session ran in: the negotiated one, else the one the target pinned."""
    era = (trace.initialized or {}).get("protocolVersion")
    if era:
        return str(era)
    return None if target.protocol_revision == "auto" else target.protocol_revision


def apply_required(results: list[CheckResult], scenario: Scenario | None) -> None:
    if scenario:
        for check in results:
            if check.outcome != Outcome.NOT_APPLICABLE:
                check.required = scenario.required


async def _evaluate_checks(
    trace: CaseTrace,
    target: TargetConfig,
    scenario: Scenario | None,
    deadline: float,
    scenario_deadline: float,
    results: list[CheckResult],
    cursor: Cursor,
) -> None:
    """The checks that read tools, schemas, responses and fixture state."""
    if scenario is None:
        discovery = make_check(
            cursor.check_id,
            Outcome.PASS,
            "Revision-specific initialization and discovery completed",
            initialized=trace.initialized,
            tools=trace.tools,
        )
        discovery.rule_basis = "protocol_requirement"
        results.append(discovery)
        for tool in trace.tools:
            for key in ("inputSchema", "outputSchema"):
                if key not in tool:
                    continue
                cursor.check_id = f"SC001:{tool['name']}:{key}"
                remaining = deadline - time.monotonic()
                checked = await asyncio.to_thread(
                    inspect_schema,
                    tool[key],
                    cursor.check_id,
                    timeout_seconds=max(0, min(target.budgets.schema_seconds, remaining)),
                    max_bytes=target.budgets.schema_bytes,
                    max_depth=target.budgets.schema_depth,
                    resources=target.schema_resources,
                )
                checked.evidence.update({"tool": tool["name"], "schema": tool[key]})
                results.append(checked)
        untyped = sorted(
            str(tool.get("name"))
            for tool in trace.tools
            if not (
                isinstance(tool.get("inputSchema"), dict)
                and tool["inputSchema"].get("type") == "object"
            )
        )
        if untyped or trace.listing_refused:
            results.append(
                CheckResult(
                    check_id="SC007",
                    outcome=Outcome.ADVISORY,
                    required=False,
                    message="Some tool input schemas are not object schemas (no type: object)",
                    rule_basis="protocol_requirement",
                    evidence={"tools": untyped, "sdk_refused_listing": trace.listing_refused},
                )
            )
        described = {tool["name"]: kinds for tool in trace.tools if (kinds := find_hidden(tool))}
        if described:
            results.append(
                CheckResult(
                    check_id="SA006:descriptions",
                    outcome=Outcome.ADVISORY,
                    required=False,
                    message="Tool descriptions contain hidden control characters",
                    rule_basis="deployment_policy",
                    evidence={"tools": described},
                )
            )
        return
    if not trace.responses:
        return
    by_id = {call.id: call for call in scenario.planned_calls()}
    tools = {tool["name"]: tool for tool in trace.tools}
    responses = [(by_id[item["call"]], item["response"]) for item in trace.responses]
    if not scenario.output_only:
        assert trace.fixture_state is not None
        results.append(
            evaluate_behavior(
                cursor.check_id,
                scenario,
                list(by_id.values()),
                [call["arguments"] for call in trace.calls],
                responses,
                (trace.fixture_state[0], trace.fixture_state[1], trace.fixture_state[2]),
            )
        )
    for call, item in responses:
        cursor.check_id = scenario.output_check_id(call)
        output_check = await asyncio.to_thread(
            check_output,
            tools[call.tool],
            item,
            cursor.check_id,
            validation_budget(target.budgets, scenario_deadline),
            resources=target.schema_resources,
        )
        output_check.evidence.update(scenario=scenario.id, call=call.id)
        if scenario.output_only and output_check.outcome == Outcome.NOT_APPLICABLE:
            output_check.outcome = Outcome.BLOCKED
            output_check.required = scenario.required
            output_check.message = (
                "Output-only scenario requires a successful advertised output schema"
            )
        results.append(output_check)


async def evaluate_case(
    trace: CaseTrace,
    target: TargetConfig,
    scenario: Scenario | None,
    deadline: float,
    scenario_deadline: float,
    results: list[CheckResult],
    cursor: Cursor,
) -> None:
    """Append the checks a finished session earns. The target is not contacted."""
    await _evaluate_checks(trace, target, scenario, deadline, scenario_deadline, results, cursor)
    suffix = f":{scenario.id}" if scenario else ""
    results.extend(protocol_checks(negotiated_era(trace, target), trace.wire_results, suffix))
    if scenario is None and (problems := name_problems(trace.tools)):
        results.append(
            CheckResult(
                check_id="SC006",
                outcome=Outcome.ADVISORY,
                required=False,
                message="Some tool names break the spec's naming guidance",
                rule_basis="protocol_requirement",
                evidence={"tools": problems},
            )
        )
    if scenario is None and (unknown := unknown_method_check(trace.unknown_method)):
        results.append(unknown)
    if trace.stdout_noise:
        results.append(stdout_noise_check(trace, scenario))


def stdout_noise_check(trace: CaseTrace, scenario: Scenario | None) -> CheckResult:
    check = make_check(
        f"P006:{scenario.id}" if scenario else "P006",
        Outcome.FAIL,
        "The server wrote non-protocol output to stdout",
        expected="Only protocol messages on stdout",
        observed=trace.stdout_noise,
        scenario=scenario.id if scenario else None,
    )
    check.rule_basis = "protocol_requirement"
    return check
