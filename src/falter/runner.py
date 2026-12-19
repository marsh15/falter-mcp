"""Coordinate bounded maintainer runs and persist their independent results."""

import os
import platform
import time
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from falter import __version__
from falter.artifacts import command_hashes, write_bundle
from falter.evaluation import CaseTrace
from falter.executor import execute_case
from falter.findings import build_findings
from falter.models import CheckResult, Profile, TargetConfig
from falter.policy import exit_code


def assemble_result(
    *,
    target: TargetConfig,
    profile: Profile | None,
    scope_name: str,
    check_scope: list[str],
    results: list[CheckResult],
    traces: list[CaseTrace],
    evidence: list[dict[str, Any]],
    tools_inspected: set[str],
    tools_exercised: set[str],
    rpc_used: int,
    capture_used: int,
    started: str,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the result document that both the profile and automatic tiers write."""
    negotiated = sorted(
        {t.initialized["protocolVersion"] for t in traces if t.initialized} - {None}
    )
    spec_revision = negotiated[0] if len(negotiated) == 1 else target.protocol_revision
    result: dict[str, Any] = {
        "schema_version": "1",
        "run_id": str(uuid4()),
        "falter_version": __version__,
        "started_at": started,
        "finished_at": datetime.now(UTC).isoformat(),
        "scope": scope_name,
        "transport": target.transport,
        "check_scope": check_scope,
        "target_identity": target.identity,
        "profile_identity": {"id": profile.id, "version": profile.version} if profile else None,
        "fixture_adapters": {
            "filesystem": "1",
            **({"http": "1"} if profile and profile.http_fixture else {}),
        },
        "protocol_revision": target.protocol_revision,
        "negotiated_revisions": negotiated,
        "platform": {
            "system": platform.system(),
            "architecture": platform.machine(),
            "role": "controller",
        },
        "controls": {
            "execution": "trusted_native" if target.execution == "native" else "endpoint",
            "sandbox": False,
            "environment": "explicit_references",
            "process_group_cleanup": target.execution == "native",
            "network_restriction": False,
            "cpu_memory_limits": False,
        },
        "budgets": target.budgets.model_dump(),
        "tools_inspected": sorted(tools_inspected),
        "tools_exercised": sorted(tools_exercised),
        "checks": [item.model_dump(mode="json") for item in results],
        "evidence": evidence,
        "exit_code": exit_code(results),
        "findings": build_findings(results, profile, spec_revision, target.identity),
        "usage": {"rpc_calls": rpc_used, "captured_bytes": capture_used},
        **(extra or {}),
    }
    return result


async def run(target: TargetConfig, profile: Profile | None, output: Path) -> dict[str, Any]:
    if profile and profile.target_identity != target.identity:
        raise ValueError("profile target identity does not match configuration")
    if profile and (
        not profile.scenarios
        or any(
            not (
                s.output_only
                or s.expected_files
                or s.expected_json_files
                or s.expected_requests is not None
            )
            for s in profile.scenarios
        )
    ):
        raise ValueError("execution requires scenarios with independent fixture assertions")
    if platform.system() not in {"Linux", "Darwin"}:
        raise ValueError("native execution is supported on Linux and macOS only")
    sources = {*target.env.values(), *target.headers.values()}
    if profile and not set(profile.sensitive_sources).issubset(sources):
        raise ValueError("sensitive sources must be explicitly mapped by the target")
    bindings = {source: os.environ[source] for source in sources if source in os.environ}
    hashes = command_hashes(target)
    deadline = time.monotonic() + target.budgets.scan_seconds
    rpc_used = 0
    capture_used = 0
    results: list[CheckResult] = []
    traces: list[CaseTrace] = []
    evidence: list[dict[str, Any]] = []
    tools_inspected: set[str] = set()
    tools_exercised: set[str] = set()
    started = datetime.now(UTC).isoformat()
    scenarios = profile.scenarios if profile else [None]
    for scenario in scenarios:
        case = await execute_case(
            target, profile, scenario, bindings, deadline, rpc_used, capture_used
        )
        results.extend(case.checks)
        traces.append(case.trace)
        evidence.extend(case.evidence)
        rpc_used += case.rpc_calls
        capture_used += case.captured_bytes
        tools_inspected.update(case.tools_inspected)
        tools_exercised.update(case.tools_exercised)
    scope = ["P001/P002", "SC001"]
    if profile:
        scope = ["SC002"]
        scope += (
            ["B001"]
            if any(
                s.argument_mode == "valid"
                and not s.output_only
                and s.idempotency_key is None
                and s.pagination is None
                for s in profile.scenarios
            )
            else []
        )
        scope += ["B002"] if any(s.idempotency_key for s in profile.scenarios) else []
        scope += ["B003"] if any(s.pagination is not None for s in profile.scenarios) else []
        scope += ["SC003"] if any(s.argument_mode == "invalid" for s in profile.scenarios) else []
        scope += ["SA003"] if profile.forbid_secret_output else []
        scope += ["OP001"] if profile.forbid_secret_logs else []
    present = {item.check_id.split(":", 1)[0] for item in results}
    scope.extend(rule for rule in ("P003", "P004", "P005", "P006") if rule in present)
    result = assemble_result(
        target=target,
        profile=profile,
        scope_name="profile_execution" if profile else "inspection",
        check_scope=scope,
        results=results,
        traces=traces,
        evidence=evidence,
        tools_inspected=tools_inspected,
        tools_exercised=tools_exercised,
        rpc_used=rpc_used,
        capture_used=capture_used,
        started=started,
    )
    trace = {"schema_version": "1", "cases": [asdict(item) for item in traces]}
    return write_bundle(output, target, profile, result, hashes, trace)
