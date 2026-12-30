"""Judge a stored run again from its recorded trace, without starting any target."""

import asyncio
import json
import time
from pathlib import Path
from typing import Any

from falter.artifacts import load_documents
from falter.auto_checks import (
    ProbeRecord,
    ToolTrace,
    apply_confirmation,
    evaluate_auto,
    judge_reruns,
    listing_stability,
    rerun_cleanup_checks,
)
from falter.evaluation import (
    CaseTrace,
    Cursor,
    apply_required,
    evaluate_case,
    harness_check,
    inconclusive_check,
    negotiated_era,
)
from falter.http_fixture import FixtureError
from falter.hygiene import listing_hash
from falter.models import CheckResult, Profile, TargetConfig
from falter.protocol import TargetError
from falter.secret_observer import REDACTED
from falter.wire import protocol_checks

# These depend on the live stdout and stderr streams, which a trace does not keep.
NOT_REEVALUATED = ("SA003", "OP001")
# The bundle's author chose its budgets, and re-evaluation runs on the reader's machine without
# --trust-target, so they are held to these ceilings first. Each is well above its default; a
# run recorded with more shows up as a difference rather than running unbounded.
LOCAL_CEILINGS: dict[str, float] = {
    "schema_seconds": 30,
    "schema_bytes": 16 * 1024 * 1024,
    "schema_depth": 256,
    "scenario_seconds": 600,
    "scan_seconds": 3600,
}


def _locally_bounded(target: TargetConfig) -> TargetConfig:
    budgets = target.budgets
    capped = {
        name: type(getattr(budgets, name))(min(getattr(budgets, name), ceiling))
        for name, ceiling in LOCAL_CEILINGS.items()
    }
    return target.model_copy(update={"budgets": budgets.model_copy(update=capped)})


async def reevaluate(bundle: Path) -> dict[str, Any]:
    """Recompute every verdict the trace supports and compare it with the stored result."""
    documents = load_documents(bundle)
    if "trace.json" not in documents:
        raise ValueError("this bundle has no trace; it was written before re-evaluation existed")
    replay, trace, stored = (
        documents["replay.json"],
        documents["trace.json"],
        documents["result.json"],
    )
    target = _locally_bounded(TargetConfig.model_validate(replay["target"]))
    profile = Profile.model_validate(replay["profile"]) if replay["profile"] else None
    scenarios = profile.scenarios if profile else [None]
    if len(trace["cases"]) != len(scenarios):
        raise ValueError("trace does not match the recorded profile")
    scan_deadline = time.monotonic() + target.budgets.scan_seconds
    recomputed: list[CheckResult] = []
    for scenario, case in zip(scenarios, trace["cases"], strict=True):
        recorded = CaseTrace(**case)
        results: list[CheckResult] = []
        if recorded.gate:
            results.append(CheckResult.model_validate(recorded.gate, strict=False))
        cursor = Cursor(recorded.check_id)
        fixture_unobserved = (
            scenario is not None
            and not scenario.output_only
            and recorded.responses
            and recorded.fixture_state is None
            and recorded.error is not None
        )
        if recorded.session_completed and not fixture_unobserved:
            scenario_deadline = min(
                scan_deadline, time.monotonic() + target.budgets.scenario_seconds
            )
            try:
                await evaluate_case(
                    recorded, target, scenario, scan_deadline, scenario_deadline, results, cursor
                )
            except (TargetError, TimeoutError, OSError, ValueError, FixtureError) as exc:
                results.append(inconclusive_check(cursor.check_id, exc))
            except Exception as exc:
                results.append(harness_check(cursor.check_id, exc))
        elif recorded.error:
            results.append(CheckResult.model_validate(recorded.error, strict=False))
            if not recorded.session_completed:
                suffix = f":{scenario.id}" if scenario else ""
                results.extend(
                    protocol_checks(negotiated_era(recorded, target), recorded.wire_results, suffix)
                )
        apply_required(results, scenario)
        recomputed.extend(results)
    unconfirmed: list[CheckResult] = []
    if trace.get("tier") == "auto":
        reruns = {
            name: [_tool_trace(item) for item in runs] for name, runs in trace["reruns"].items()
        }
        try:
            # The whole automatic part shares the (bounded) scan budget, however many records
            # the bundle holds.
            async with asyncio.timeout(max(0.0, scan_deadline - time.monotonic())):
                original = await evaluate_auto(
                    [_tool_trace(item) for item in trace["tools"]],
                    target.budgets,
                    target.schema_resources,
                )
                judged = await judge_reruns(reruns, target.budgets, target.schema_resources)
        except TimeoutError as exc:
            raise ValueError("re-evaluation ran past its time budget") from exc
        confirmed, unconfirmed = apply_confirmation(original, judged)
        recomputed.extend(confirmed)
        recomputed.extend(rerun_cleanup_checks(reruns))
        stability = listing_stability(
            [_tool_trace(item) for item in trace["tools"]], listing_hash(trace["cases"][0]["tools"])
        )
        if stability:
            recomputed.append(stability)
    # Profile runs judge these from live output streams, which a trace does not keep. The
    # automatic tier records where each planted credential was seen, so it can judge them again.
    skipped_families = () if trace.get("tier") == "auto" else NOT_REEVALUATED
    kept = [c for c in stored["checks"] if not c["check_id"].startswith(skipped_families)]
    skipped = len(stored["checks"]) - len(kept)
    again = [item.model_dump(mode="json") for item in recomputed]
    again_unconfirmed = [item.model_dump(mode="json") for item in unconfirmed]
    differing_checks = _differing(kept, again)
    differing = differing_checks + _differing(stored.get("unconfirmed", []), again_unconfirmed)

    # Redaction can change whether a value satisfies its schema. A verdict that rests on content
    # the bundle no longer holds cannot be judged again: neither identical nor different. The same
    # goes for values that were shortened to fit, which nothing in the verdict itself shows.
    def is_undecided(item: dict[str, Any]) -> bool:
        return "shortened_over_bytes" in trace or bool(
            (target.env or target.headers)
            and item["stored"]
            and REDACTED in json.dumps(item["stored"])
        )

    undecided = [item for item in differing if is_undecided(item)]
    differing = [item for item in differing if not is_undecided(item)]
    return {
        "checks": len(kept)
        - sum(1 for item in differing_checks if item["stored"] and is_undecided(item)),
        "not_reevaluated": skipped,
        "differences": differing,
        "undecided": [item["check_id"] for item in undecided],
        "identical": not differing and not undecided,
    }


def _tool_trace(item: dict[str, Any]) -> ToolTrace:
    return ToolTrace(
        name=item["name"],
        tool=item["tool"],
        note=item["note"],
        seed_paths=item.get("seed_paths", []),
        fs_root=item.get("fs_root"),
        listing_hash=item.get("listing_hash"),
        canary=item.get("canary"),
        credentials=item.get("credentials", {}),
        local_access_documented=item.get("local_access_documented", False),
        shutdown=item.get("shutdown"),
        startup_leaks=item.get("startup_leaks", []),
        shutdown_leaks=item.get("shutdown_leaks", []),
        container=item.get("container"),
        canary_error=item.get("canary_error"),
        probes=[ProbeRecord(**probe) for probe in item["probes"]],
    )


def _differing(stored: list[dict[str, Any]], again: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {"check_id": (old or new)["check_id"], "stored": old, "recomputed": new}
        for old, new in _pair(stored, again)
        if old != new
    ]


def _pair(left: list[dict[str, Any]], right: list[dict[str, Any]]) -> list[tuple[Any, Any]]:
    size = max(len(left), len(right))
    return [
        (left[i] if i < len(left) else None, right[i] if i < len(right) else None)
        for i in range(size)
    ]
