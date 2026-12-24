"""Execute a single isolated scenario or inspection."""

import asyncio
import time
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from falter.contract_checks import validate_arguments
from falter.evaluation import (
    CaseTrace,
    Cursor,
    apply_required,
    evaluate_case,
    harness_check,
    inconclusive_check,
    make_check,
    negotiated_era,
    validation_budget,
)
from falter.fixtures import FileFixture
from falter.http_fixture import ControlledHttpFixture, FixtureError
from falter.http_transport import HttpSession
from falter.models import CheckResult, Outcome, Profile, Scenario, ScenarioCall, TargetConfig
from falter.observations import observe
from falter.protocol import TargetError
from falter.sensitive_checks import check_sensitive_policy
from falter.transport import UNKNOWN_METHOD, NativeSession
from falter.wire import protocol_checks

# Builds the server session for a case, for runs that start the server some other way.
SessionFactory = Callable[[TargetConfig, Path], NativeSession]


@dataclass
class CaseResult:
    checks: list[CheckResult]
    evidence: list[dict[str, Any]]
    rpc_calls: int
    captured_bytes: int
    tools_inspected: set[str]
    tools_exercised: set[str]
    trace: CaseTrace


def _bind(
    value: Any, root: Path, http_url: str | None = None, environment: dict[str, str] | None = None
) -> Any:
    if value == "${fixture}":
        return str(root)
    if value == "${fixture_http}":
        if http_url is None:
            raise ValueError("HTTP fixture binding is unavailable")
        return http_url
    if isinstance(value, str) and value.startswith("${env:") and value.endswith("}"):
        source = value[6:-1]
        if environment is None or source not in environment:
            raise ValueError("explicit environment binding is unavailable")
        return environment[source]
    if isinstance(value, dict):
        return {key: _bind(item, root, http_url, environment) for key, item in value.items()}
    if isinstance(value, list):
        return [_bind(item, root, http_url, environment) for item in value]
    return value


async def execute_case(
    target: TargetConfig,
    profile: Profile | None,
    scenario: Scenario | None,
    bindings: dict[str, str],
    deadline: float,
    rpc_used: int,
    capture_used: int,
    session_factory: SessionFactory | None = None,
    seed: tuple[dict[str, str], dict[str, str]] | None = None,
) -> CaseResult:
    initial_rpc = rpc_used
    initial_capture = capture_used
    results: list[CheckResult] = []
    evidence: list[dict[str, Any]] = []
    tools_inspected: set[str] = set()
    tools_exercised: set[str] = set()
    # Every case gets fresh fixtures and a protocol context; native cases also get a new process.
    session: NativeSession | HttpSession | None = None
    response: dict[str, Any] | None = None
    responses: list[tuple[ScenarioCall, dict[str, Any], dict[str, Any]]] = []
    calls = scenario.planned_calls() if scenario else []
    session_completed = False
    result_id = scenario.behavior_check_id() if scenario else "P001/P002"
    if scenario and scenario.output_only:
        result_id = f"SC002:{scenario.id}"
    trace = CaseTrace(scenario.id if scenario else None, result_id)
    cursor = Cursor(result_id)
    try:
        remaining_time = deadline - time.monotonic()
        remaining_rpc = target.budgets.rpc_calls - rpc_used
        remaining_capture = target.budgets.capture_bytes - capture_used
        if remaining_time <= 0 or remaining_rpc <= 0 or remaining_capture <= 0:
            raise TargetError("scan execution budget exhausted")
        scenario_deadline = min(deadline, time.monotonic() + target.budgets.scenario_seconds)
        effective = target.model_copy(
            update={
                "budgets": target.budgets.model_copy(
                    update={"rpc_calls": remaining_rpc, "capture_bytes": remaining_capture}
                )
            }
        )
        with ExitStack() as stack:
            files, links = seed or (profile.seed_files if profile else {}, {})
            fixture = stack.enter_context(FileFixture(files, links))
            backend = (
                stack.enter_context(
                    ControlledHttpFixture(
                        profile.http_fixture,
                        target.budgets.message_bytes,
                        target.budgets.rpc_calls,
                    )
                )
                if profile and profile.http_fixture
                else None
            )
            async with asyncio.timeout(min(target.budgets.scenario_seconds, remaining_time)):
                if target.transport != "stdio":
                    session = HttpSession(effective)
                elif session_factory is not None:
                    session = session_factory(effective, fixture.root)
                else:
                    session = NativeSession(effective, fixture.root, tolerate_stdout_noise=True)
                async with session:
                    initialized = await session.initialize()
                    trace.initialized = initialized
                    tools = (
                        await session.list_tools()
                        if "tools" in initialized.get("capabilities", {})
                        else []
                    )
                    trace.tools = tools
                    listed = [tool["name"] for tool in tools]
                    names = set(listed)
                    tools_inspected.update(names)
                    if scenario is None:
                        if isinstance(session, NativeSession):
                            trace.unknown_method = {
                                "method": UNKNOWN_METHOD,
                                "reply": await session.probe_unknown_method(),
                            }
                    elif any(call.tool not in names for call in calls):
                        blocked = make_check(
                            result_id,
                            Outcome.BLOCKED,
                            "Approved tool was not discovered",
                            tools=sorted({call.tool for call in calls} - names),
                        )
                        results.append(blocked)
                        trace.gate = blocked.model_dump(mode="json")
                    elif ambiguous := sorted(
                        {call.tool for call in calls if listed.count(call.tool) > 1}
                    ):
                        blocked = make_check(
                            result_id,
                            Outcome.BLOCKED,
                            "Approved tool name is listed more than once, so its contract is "
                            "ambiguous",
                            tools=ambiguous,
                        )
                        results.append(blocked)
                        trace.gate = blocked.model_dump(mode="json")
                    else:
                        prepared = []
                        # Validate the entire approved sequence before any side effect.
                        for call in calls:
                            tool = next(tool for tool in tools if tool["name"] == call.tool)
                            arguments = _bind(
                                call.arguments,
                                fixture.root.resolve(),  # As in the FALTER_FIXTURE it gets.
                                backend.url if backend else None,
                                bindings,
                            )
                            preflight = await asyncio.to_thread(
                                validate_arguments,
                                tool,
                                arguments,
                                result_id,
                                validation_budget(target.budgets, scenario_deadline),
                                scenario.argument_mode,
                                resources=target.schema_resources,
                            )
                            if preflight.outcome != Outcome.PASS:
                                preflight.evidence.update(scenario=scenario.id, call=call.id)
                                results.append(preflight)
                                trace.gate = preflight.model_dump(mode="json")
                                break
                            prepared.append((call, tool, arguments))
                            # Recorded before anything is sent, so a call that stops the case
                            # still shows what it was given.
                            trace.calls.append(
                                {"id": call.id, "tool": call.tool, "arguments": arguments}
                            )
                        else:
                            for call, tool, arguments in prepared:
                                response = (
                                    await session.call_tool(
                                        call.tool, arguments, call.continuations
                                    )
                                    if call.continuations
                                    else await session.call_tool(call.tool, arguments)
                                )
                                tools_exercised.add(call.tool)
                                responses.append((call, tool, response))
                                trace.responses.append({"call": call.id, "response": response})
                                if response.get("isError", False):
                                    break
                session_completed = trace.session_completed = True
                trace.wire_results = session.wire_results
                if isinstance(session, NativeSession):
                    trace.stdout_noise = session.stdout_noise
                    trace.listing_refused = session.listing_refused
                # Observe only after target cleanup; the tool response is not the state oracle.
                if scenario is not None and response is not None and not scenario.output_only:
                    if backend is not None:
                        await asyncio.to_thread(
                            backend.finish,
                            max(0, min(2.1, scenario_deadline - time.monotonic())),
                        )
                    trace.fixture_state = list(
                        observe(fixture, backend, scenario, target.budgets.message_bytes)
                    )
                await evaluate_case(
                    trace, target, scenario, deadline, scenario_deadline, results, cursor
                )
    except (TargetError, TimeoutError, OSError, ValueError, FixtureError) as exc:
        stopped = inconclusive_check(cursor.check_id, exc)
        results.append(stopped)
        trace.error = stopped.model_dump(mode="json")
    except Exception as exc:
        stopped = harness_check(cursor.check_id, exc)
        results.append(stopped)
        trace.error = stopped.model_dump(mode="json")
    finally:
        if not session_completed and session is not None:
            # The SDK can reject a malformed result before any check sees it. The raw messages
            # are still here, so the spec rules that rest on them can be judged anyway.
            trace.wire_results = session.wire_results
            if isinstance(session, NativeSession):
                trace.stdout_noise = session.stdout_noise
                trace.listing_refused = session.listing_refused
            suffix = f":{scenario.id}" if scenario else ""
            results.extend(
                protocol_checks(negotiated_era(trace, target), trace.wire_results, suffix)
            )
        apply_required(results, scenario)
        if session:
            if profile and scenario:
                results.extend(
                    check_sensitive_policy(
                        profile,
                        session.secret_events,
                        scenario=scenario.id,
                        completed=len(responses) == len(calls) and session_completed,
                        endpoint=target.execution == "endpoint",
                        required=scenario.required,
                    )
                )
            captured = session.evidence  # Built and redacted afresh on every access.
            rpc_used += session.rpc_calls
            capture_used += sum(
                captured.get(key, 0) for key in ("stdout_bytes", "stderr_bytes", "http_bytes")
            )
            evidence.append({"scenario": scenario.id if scenario else None, **captured})
    return CaseResult(
        results,
        evidence,
        rpc_used - initial_rpc,
        capture_used - initial_capture,
        tools_inspected,
        tools_exercised,
        trace,
    )
