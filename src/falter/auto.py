"""The automatic tier: probe every tool of one server that runs without a profile.

Isolation is what authorizes these calls, never a tool's own annotations. Native execution
is therefore refused unless the operator owns the server and says so with a flag.
"""

import asyncio
import platform
import re
import secrets
import time
from contextlib import AsyncExitStack
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from falter.artifacts import command_hashes, reject_embedded_secrets, write_bundle
from falter.auto_checks import (
    CONCURRENCY,
    CONCURRENT_KIND,
    CONFIRMABLE,
    DEADLINE_NOTE,
    HARNESS_NOTE,
    REJECTED_KINDS,
    REPEAT_KIND,
    REQUIRED_CONFIRMATIONS,
    SERIAL_KIND,
    UNEXERCISED_NOTE,
    ProbeRecord,
    ToolTrace,
    apply_confirmation,
    coverage,
    evaluate_auto,
    failing_tools,
    judge_reruns,
    listing_stability,
    rerun_cleanup_checks,
)
from falter.contract_checks import validate_arguments
from falter.errors import BudgetExceeded, RequestDeadlineExceeded, TargetError, describe
from falter.evaluation import validation_budget
from falter.executor import execute_case
from falter.fixtures import FileFixture, diff_snapshots
from falter.hygiene import listing_hash
from falter.models import Budgets, CheckResult, Outcome, TargetConfig
from falter.probes.chain import LISTING_PREFIXES, derive_hints
from falter.probes.escape import canary_seeds, escape_arguments, outside_root
from falter.probes.plan import plan_probes, qualified_hints
from falter.probes.ssrf import ssrf_arguments, url_parameter
from falter.probes.synth import CannotSynthesize, synthesize
from falter.runner import assemble_result
from falter.sandbox.canary import Canary, CanaryEvidenceError
from falter.sandbox.recipe import Recipe, ScanSetup, Seed
from falter.sandbox.runtime import ContainerReport, ContainerSession, Sandbox
from falter.schema import size_problem
from falter.transport import NativeSession

MAX_TOOLS = 100
CHECK_SCOPE = ["P001/P002", "SC001", "SC002", "SC003", "B005"]


MAX_RECORDED_CHANGES = 50
SIGKILL_EXIT = 137  # 128 + 9, as `docker run` reports it


def _bounded_changes(changes: list[str], fs_root: str | None) -> tuple[list[str], int]:
    """Keep at most MAX_RECORDED_CHANGES, listing changes outside the declared root first.

    Containment checks look for exactly those, so a server cannot push one out of the record
    by making many harmless changes inside the root. Returns the kept list and the number left
    out.
    """
    if fs_root:
        changes = sorted(changes, key=lambda change: not outside_root([change], fs_root))
    kept = changes[:MAX_RECORDED_CHANGES]
    return kept, len(changes) - len(kept)


_WORK = re.compile(r"(?<![A-Za-z0-9_.-])/work(?=/|$)")


def _bind_work(value: Any, root: Path) -> Any:
    """Inside a container /work is real; natively it is the temporary fixture.

    A value such as `--output=/work/x` is bound too, so option-injection payloads point at the
    fixture and not at the real /work of whoever runs the scan.
    """
    if isinstance(value, str):
        return _WORK.sub(lambda _: str(root), value)
    if isinstance(value, dict):
        return {key: _bind_work(item, root) for key, item in value.items()}
    if isinstance(value, list):
        return [_bind_work(item, root) for item in value]
    return value


def _portable_hints(derived: dict[str, Any], root: Path) -> dict[str, Any]:
    """Listed values a later tool can use, although every tool gets a fixture of its own.

    A native server names files by where its own temporary fixture was, and that is gone by the
    time the next tool runs. Those paths are written back as /work. Any other absolute path is
    left out: it is a real file of whoever runs the scan, not something to hand to a tool.
    """
    portable = {}
    for key, value in derived.items():
        if isinstance(value, str):
            for spelling in (str(root.resolve()), str(root)):
                value = value.replace(spelling, "/work")
            path = value.removeprefix("file://")
            if path.startswith("/") and not _WORK.match(path):
                continue
        portable[key] = value
    return portable


def _with_repeat(records: list[ProbeRecord]) -> list[ProbeRecord]:
    """Repeat the plausible call: annotation checks compare it, and B007 needs it to be stable."""
    first = records[0]
    again = ProbeRecord(REPEAT_KIND, "the plausible call, repeated", first.arguments, "established")
    return [first, again, *records[1:]]


def _with_concurrency(records: list[ProbeRecord]) -> list[ProbeRecord]:
    """Last of all: the plausible call made several times at once.

    The calls before it may have changed the answer for good reasons, so one more serial call
    goes first to give the simultaneous ones something current to be compared with.
    """
    arguments = records[0].arguments
    reason = f"the plausible call, made {CONCURRENCY} times at once"
    return [
        *records,
        ProbeRecord(SERIAL_KIND, "the plausible call, on its own again", arguments, "established"),
        ProbeRecord(CONCURRENT_KIND, reason, arguments, "established"),
    ]


async def _checked(
    tool: dict[str, Any],
    target: TargetConfig,
    kind: str,
    reason: str,
    arguments: dict[str, Any],
    deadline: float,
    token: str | None = None,
) -> ProbeRecord:
    """A planned call and whether an independent validator agrees with what it is meant to be."""
    checked = await asyncio.to_thread(
        validate_arguments,
        tool,
        arguments,
        "auto",
        validation_budget(target.budgets, deadline),
        "invalid" if kind in REJECTED_KINDS else "valid",
        target.schema_resources,
    )
    established = "established" if checked.outcome == Outcome.PASS else "unproven"
    return ProbeRecord(kind, reason, arguments, established, token=token)


# The schema is the server's own data and need not be a valid one; SC001 judges it.
_MALFORMED = (TypeError, AttributeError, KeyError, ValueError, ArithmeticError, RecursionError)


def _plausible(schema: dict[str, Any]) -> Any:
    """Arguments the schema should accept, or CannotSynthesize."""
    # A schema with no type, properties or combinators accepts any object: an empty call.
    constraints = ("type", "properties", "anyOf", "oneOf", "allOf", "$ref", "enum", "const")
    return synthesize(schema) if any(key in schema for key in constraints) else {}


def _takes_url(tool: dict[str, Any], hints: dict[str, Any], budgets: Budgets) -> bool:
    """Will `_plan` have a URL parameter to probe? It may be one the schema only requires."""
    schema = tool.get("inputSchema")
    if not isinstance(schema, dict):
        return False
    if size_problem(schema, budgets.schema_bytes, budgets.schema_depth):
        return False
    try:
        base = _plausible(schema)
        if not isinstance(base, dict):
            return False
        return url_parameter(tool, {**base, **qualified_hints(tool, hints)}) is not None
    except (CannotSynthesize, *_MALFORMED):
        return False


async def _plan(
    tool: dict[str, Any],
    target: TargetConfig,
    hints: dict[str, Any],
    listed: dict[str, Any],
    deadline: float,
    fs_root: str | None = None,
    ssrf_token: str | None = None,
) -> tuple[list[ProbeRecord], str | None]:
    """Plan and independently validate one tool's probes.

    Every validation gets only the time left before the scan deadline, which raises
    TimeoutError once it has passed.
    """
    schema = tool.get("inputSchema")
    if not isinstance(schema, dict):
        return [], "the tool has no input schema"
    budgets = target.budgets
    if problem := size_problem(schema, budgets.schema_bytes, budgets.schema_depth):
        return [], f"the input schema was not read: {problem}"
    try:
        base = _plausible(schema)
    except CannotSynthesize as exc:
        return [], f"no plausible valid input: {exc}"
    if not isinstance(base, dict):
        return [], "the input schema is not an object"
    records: list[ProbeRecord] = []
    note = ""
    # A listed value the schema refuses must not cost the operator's hints.
    sources: list[tuple[dict[str, Any], dict[str, Any]]] = [(hints, listed), (hints, {}), ({}, {})]
    for given, found in [item for n, item in enumerate(sources) if item not in sources[:n]]:
        probes = plan_probes(tool, [base], given, found)
        # A default or a listed value that many parameters share can add up to gigabytes, and what
        # is planned is also recorded.
        if probes and (
            problem := size_problem(probes[0].arguments, budgets.message_bytes, 64, "Arguments")
        ):
            # Calls the schema already refused say more than one that was too large to try.
            note = note or f"no plausible valid input: {problem}"
            continue
        note = "the plausible valid input could not be established"
        records = [
            await _checked(tool, target, probe.kind, probe.reason, probe.arguments, deadline)
            for probe in probes
        ]
        if records and records[0].validation == "established":
            plausible = records[0].arguments
            planned = _with_repeat(records)
            # Calls that try to leave the declared root, for tools that take a path or text.
            for escape, arguments in escape_arguments(tool, plausible, fs_root) if fs_root else []:
                planned.append(
                    await _checked(tool, target, escape.kind, escape.reason, arguments, deadline)
                )
            # Outbound requests, for a tool that takes a URL, when a canary is running.
            for item, arguments in (
                ssrf_arguments(tool, plausible, ssrf_token) if ssrf_token else []
            ):
                planned.append(
                    await _checked(
                        tool, target, item.kind, item.reason, arguments, deadline, item.token
                    )
                )
            return _with_concurrency(planned), None
    return records, note


async def _call_together(
    session: NativeSession, name: str, arguments: dict[str, Any]
) -> list[dict[str, Any]]:
    """Call one tool CONCURRENCY times at once and keep each call's own outcome."""

    async def one() -> dict[str, Any]:
        try:
            return {"response": await session.call_tool(name, arguments), "error": None}
        except TargetError as exc:
            return {"response": None, "error": str(exc), "budget_limited": _budget_limited(exc)}

    return list(await asyncio.gather(*(one() for _ in range(CONCURRENCY))))


def _budget_limited(error: TargetError) -> bool:
    return isinstance(error, BudgetExceeded) and not isinstance(error, RequestDeadlineExceeded)


def _sandbox_stop(report: ContainerReport, record: ProbeRecord) -> str | None:
    """Why a call that ended the server cannot be blamed on it, or None if it can.

    Docker sometimes leaves `OOMKilled` false for good after a memory-limit kill, so a server
    that died of SIGKILL without that flag has an unknown cause, not a proven crash.
    """
    if not record.sent or record.responsive is not False:
        return None
    if report.oom_killed:
        return "the container hit its memory limit"
    if record.exit_code == SIGKILL_EXIT:
        return "the container was killed with SIGKILL and Docker did not report why"
    return None


async def _run_session(
    target: TargetConfig,
    trace: ToolTrace,
    setup: ScanSetup,
    deadline: float,
    sandbox: Sandbox | None = None,
    beacon: Canary | None = None,
) -> tuple[str | None, int, int, dict[str, Any], dict[str, Any]]:
    """Send the established probes to a fresh server process, recording what happened."""
    name, records = trace.name, trace.probes
    derived: dict[str, Any] = {}
    evidence: dict[str, Any] = {}
    # Every tool gets a fresh server process, so the call and capture budgets apply to each
    # session. A scan-wide budget would run out on a server with many failing tools, and the
    # confirmation reruns that need it most would then silently not run. Total time is bounded
    # by the scan deadline instead.
    if time.monotonic() >= deadline:
        return DEADLINE_NOTE, 0, 0, derived, evidence
    effective = target
    note: str | None = None
    used_rpc = used_capture = 0
    seen: set[tuple[str, str]] = set()
    with FileFixture(setup.seed.files, setup.seed.symlinks) as fixture:
        session: NativeSession | None = None
        try:
            async with asyncio.timeout(max(0.1, deadline - time.monotonic())):
                # A tool with outbound-request probes runs inside the canary's network namespace,
                # which reaches the canary and nothing else. Every other tool has no network.
                joined = beacon is not None and any(r.token for r in records)
                session = (
                    sandbox.session(
                        effective,
                        fixture.root,
                        trace.credentials,
                        beacon.network if beacon is not None and joined else "none",
                    )
                    if sandbox
                    else NativeSession(
                        effective,
                        fixture.root,
                        tolerate_stdout_noise=True,
                        synthetic_env=trace.credentials,
                    )
                )
                async with session:
                    await session.initialize()
                    trace.listing_hash = listing_hash(await session.list_tools())
                    trace.seed_paths = sorted(fixture.snapshot())
                    seen = _planted(session)
                    # Bundles up to 0.1.2 gave all probes of a tool one token.
                    tokens = [record.token for record in records if record.token]
                    marks: dict[int, int] = {}
                    trace.startup_leaks = [{"source": s, "channel": c} for s, c in sorted(seen)]
                    for record in records:
                        if record.validation != "established":
                            continue
                        # In a container /work is real; natively it is the temporary fixture.
                        arguments = (
                            record.arguments
                            if sandbox
                            else _bind_work(record.arguments, fixture.root.resolve())
                        )
                        if arguments != record.arguments:
                            checked = await asyncio.to_thread(
                                validate_arguments,
                                trace.tool,
                                arguments,
                                "auto",
                                validation_budget(target.budgets, deadline),
                                "invalid" if record.kind in REJECTED_KINDS else "valid",
                                target.schema_resources,
                            )
                            if checked.outcome != Outcome.PASS:
                                if record.kind == "valid":
                                    raise TargetError(
                                        "could not establish the contract for fixture-bound "
                                        "arguments"
                                    )
                                # The fixture's own path can be longer than a parameter allows.
                                # That rules out this call, not the ones after it.
                                record.validation = "unproven"
                                continue
                        if beacon is not None and record.token:
                            marks[id(record)] = len(beacon.hits_with(record.token))
                        before = fixture.snapshot()
                        record.sent = True
                        if record.kind == CONCURRENT_KIND:
                            record.outcomes = await _call_together(session, name, arguments)
                            limited = next(
                                (item for item in record.outcomes if item.get("budget_limited")),
                                None,
                            )
                            if limited is not None:
                                raise BudgetExceeded(limited["error"])
                            record.response = record.outcomes[0]["response"]
                        else:
                            try:
                                record.response = await session.call_tool(name, arguments)
                            except TargetError as exc:
                                if _budget_limited(exc):
                                    raise
                                record.error = str(exc)
                        if beacon is not None and record.token:
                            # The canary's log reaches the host through a mount; let it settle.
                            await asyncio.sleep(0.3)
                            record.canary_hits = beacon.hits_with(record.token)[marks[id(record)] :]
                        after = fixture.snapshot()
                        record.state_changed = after != before
                        record.changes, record.changes_omitted = _bounded_changes(
                            diff_snapshots(before, after, limit=None), trace.fs_root
                        )
                        if record.response is None:
                            record.exit_code = await session.wait_exit()
                        record.responsive = await session.responsive()
                        now = _planted(session)
                        record.leaks = [{"source": s, "channel": c} for s, c in sorted(now - seen)]
                        seen = now
                        if record.kind == "valid" and record.response:
                            derived = derive_hints(name, record.response.get("structuredContent"))
                            if not sandbox:
                                derived = _portable_hints(derived, fixture.root)
                        if not record.responsive:
                            break
                    for record in records:
                        # A request can reach the log after its own call was read. A token no
                        # other probe has lets a last look still credit the right one.
                        if (
                            beacon is not None
                            and record.token
                            and record.sent
                            and tokens.count(record.token) == 1
                        ):
                            record.canary_hits = beacon.hits_with(record.token)[marks[id(record)] :]
        except (TargetError, TimeoutError, OSError, ValueError) as exc:
            if isinstance(exc, CanaryEvidenceError):
                trace.canary_error = str(exc)
            note = f"{UNEXERCISED_NOTE}: {type(exc).__name__}: {describe(exc)}"
        except Exception as exc:
            # One tool's session must not take the rest of the scan's evidence with it.
            note = f"{HARNESS_NOTE}: {type(exc).__name__}: {describe(exc)}"
        if isinstance(session, ContainerSession) and session.report is not None:
            trace.container = session.report.as_dict()
            for record in records:
                record.harness = _sandbox_stop(session.report, record)
        if session is not None:
            trace.shutdown = session.shutdown
            trace.shutdown_leaks = [
                {"source": source, "channel": channel}
                for source, channel in sorted(_planted(session) - seen)
            ]
            captured = session.evidence  # Built and redacted afresh on every access.
            used_rpc = session.rpc_calls
            used_capture = captured["stdout_bytes"] + captured["stderr_bytes"]
            evidence = {"tool": name, **{k: v for k, v in captured.items() if k != "messages"}}
    return note, used_rpc, used_capture, derived, evidence


async def _probe_tool(
    target: TargetConfig,
    tool: dict[str, Any],
    setup: ScanSetup,
    listed: dict[str, Any],
    deadline: float,
    canary: str | None = None,
    credentials: dict[str, str] | None = None,
    sandbox: Sandbox | None = None,
    beacon: Canary | None = None,
) -> tuple[ToolTrace, int, int, dict[str, Any], dict[str, Any]]:
    """Plan one tool's probes, then run them in a fresh server process and fixture."""
    token = f"falter-ssrf-{secrets.token_hex(6)}" if beacon else None
    try:
        # Planning starts schema workers, so it is held to the scan deadline like the calls.
        hints = dict(setup.seed_hints)
        records, note = await _plan(tool, target, hints, listed, deadline, setup.fs_root, token)
    except TimeoutError:
        records, note = [], DEADLINE_NOTE
    except _MALFORMED as exc:
        records, note = [], f"the input schema is malformed: {type(exc).__name__}: {exc}"
    trace = ToolTrace(
        name=tool["name"],
        tool=tool,
        probes=records,
        note=note,
        fs_root=setup.fs_root,
        canary=canary,
        credentials=dict(credentials or {}),
        local_access_documented=setup.local_access_documented,
    )
    if note:
        return trace, 0, 0, {}, {}
    ran, rpc, captured, derived, evidence = await _run_session(
        target, trace, setup, deadline, sandbox, beacon
    )
    trace.note = ran
    return trace, rpc, captured, derived, evidence


async def _rerun(
    target: TargetConfig,
    trace: ToolTrace,
    setup: ScanSetup,
    deadline: float,
    sandbox: Sandbox | None = None,
    beacon: Canary | None = None,
) -> tuple[ToolTrace, int, int]:
    """Repeat a tool's exact probes from scratch: new process, new fixture."""
    fresh = [
        ProbeRecord(p.kind, p.reason, p.arguments, p.validation, token=p.token)
        for p in trace.probes
        if p.validation == "established"
    ]
    again = ToolTrace(
        trace.name,
        trace.tool,
        fresh,
        fs_root=trace.fs_root,
        canary=trace.canary,
        credentials=dict(trace.credentials),
        local_access_documented=trace.local_access_documented,
    )
    again.note, rpc, captured, _, _ = await _run_session(
        target, again, setup, deadline, sandbox, beacon
    )
    return again, rpc, captured


def _planted(session: NativeSession) -> set[tuple[str, str]]:
    """Which planted credentials have been seen so far, and on which stream."""
    return {
        (event["source"], event["channel"])
        for event in session.secret_events
        if event["source"].startswith("synthetic:")
    }


def _with_canaries(setup: ScanSetup, canary: str | None) -> ScanSetup:
    """Add the planted secret and escape symlink around the declared root to the seeds."""
    if not setup.fs_root or canary is None:
        return setup
    files, links = canary_seeds(setup.fs_root, canary)
    if files.keys() & setup.seed.files.keys() or links.keys() & setup.seed.symlinks.keys():
        raise ValueError("the setup seeds a path Falter needs for its containment canaries")
    seed = Seed(files={**files, **setup.seed.files}, symlinks={**links, **setup.seed.symlinks})
    return setup.model_copy(update={"seed": seed})


def _sandbox_controls(sandbox: Sandbox, canary_network: bool) -> dict[str, Any]:
    return {
        "execution": "sandboxed_container",
        "sandbox": True,
        "runtime": "docker",
        "image": sandbox.image,
        "environment": "synthetic_only",
        "process_group_cleanup": True,
        "network_restriction": True,
        "canary_network": canary_network,
        "cpu_memory_limits": True,
    }


def _sandbox_replay(sandbox: Sandbox | None, recipe: Recipe | None) -> dict[str, Any]:
    if sandbox is None:
        return {}
    return {
        "sandbox": {
            "image": sandbox.image,
            "command": sandbox.command,
            "recipe": recipe.model_dump(mode="json") if recipe else None,
        }
    }


async def run_auto(
    target: TargetConfig,
    output: Path,
    *,
    allow_native: bool = False,
    setup: ScanSetup | None = None,
    sandbox: Sandbox | None = None,
    recipe: Recipe | None = None,
) -> dict[str, Any]:
    """Probe a server. A sandbox is what authorizes calls; without one, native needs consent."""
    # The canary container is removed whatever happened, including a failed scan, and only after
    # the bundle is written, so a failed removal cannot cost the evidence.
    async with AsyncExitStack() as cleanup:
        return await _run_auto(
            target,
            output,
            allow_native=allow_native,
            setup=setup,
            sandbox=sandbox,
            recipe=recipe,
            cleanup=cleanup,
        )


async def _run_auto(
    target: TargetConfig,
    output: Path,
    *,
    allow_native: bool,
    setup: ScanSetup | None,
    sandbox: Sandbox | None,
    recipe: Recipe | None,
    cleanup: AsyncExitStack[bool | None],
) -> dict[str, Any]:
    if target.execution != "native" or target.transport != "stdio":
        raise ValueError("the automatic tier runs stdio servers only")
    if sandbox is None and not allow_native:
        raise ValueError("native automatic execution needs --allow-native-auto")
    if platform.system() not in {"Linux", "Darwin"}:
        raise ValueError("this host is not supported: Linux and macOS only")
    setup = setup or ScanSetup(schema_version="1")
    reject_embedded_secrets(target, setup)  # before any tool is called, not after
    given = dict(setup.seed_hints)
    FileFixture(setup.seed.files, setup.seed.symlinks)  # reject unsafe seeds before anything starts
    canary = f"falter-canary-{secrets.token_hex(8)}" if setup.fs_root else None
    effective = _with_canaries(setup, canary)
    credentials = {
        name: f"falter-sentinel-{name.lower()}-{secrets.token_hex(6)}"
        for name in setup.fake_credentials
    }
    started = datetime.now(UTC).isoformat()
    deadline = time.monotonic() + target.budgets.scan_seconds
    factory = (
        (lambda session_target, root: sandbox.session(session_target, root)) if sandbox else None
    )
    # The inspection session needs the same seeded files as the rest: a server that checks its
    # allowed directory at startup will not start in an empty fixture.
    seed = (effective.seed.files, effective.seed.symlinks)
    inspection = await execute_case(target, None, None, {}, deadline, 0, 0, factory, seed)
    rpc_used, capture_used = inspection.rpc_calls, inspection.captured_bytes
    evidence = list(inspection.evidence)
    # A call names its tool, so a name listed twice (SC006 notes it) is one tool to call.
    distinct: dict[str, dict[str, Any]] = {}
    for tool in inspection.trace.tools:
        distinct.setdefault(tool["name"], tool)
    tools, omitted = list(distinct.values())[:MAX_TOOLS], list(distinct.values())[MAX_TOOLS:]
    beacon: Canary | None = None
    if sandbox is not None and any(_takes_url(tool, given, target.budgets) for tool in tools):
        # Some tool takes a URL, so outbound requests can be tested: start the canary network.
        beacon = await Canary.start(sandbox.scan_id)
        cleanup.push_async_callback(beacon.stop)
    # Listing and search tools first: their results can supply identifiers for later tools.
    ordered = sorted(tools, key=lambda tool: not tool["name"].lower().startswith(LISTING_PREFIXES))
    chained: dict[str, Any] = {}
    traces: list[ToolTrace] = []
    exercised: set[str] = set()
    for tool in ordered:
        trace, rpc, captured, derived, session_evidence = await _probe_tool(
            target,
            tool,
            effective,
            chained,
            deadline,
            canary,
            credentials,
            sandbox,
            beacon,
        )
        traces.append(trace)
        rpc_used += rpc
        capture_used += captured
        evidence.extend([session_evidence] if session_evidence else [])
        for key, value in derived.items():
            chained.setdefault(key, value)
        if any(probe.sent for probe in trace.probes):
            exercised.add(tool["name"])
    original = await evaluate_auto(traces, target.budgets, target.schema_resources)
    # A failure counts only if it reproduces from scratch, in a new process and fixture.
    by_name = {trace.name: trace for trace in traces}
    reruns: dict[str, list[ToolTrace]] = {}
    for name in failing_tools(original):
        for _ in range(REQUIRED_CONFIRMATIONS):
            again, rpc, captured = await _rerun(
                target, by_name[name], effective, deadline, sandbox, beacon
            )
            reruns.setdefault(name, []).append(again)
            rpc_used += rpc
            capture_used += captured
    confirmed, unconfirmed = apply_confirmation(
        original, await judge_reruns(reruns, target.budgets, target.schema_resources)
    )
    confirmed.extend(rerun_cleanup_checks(reruns))
    stability = listing_stability(traces, listing_hash(inspection.trace.tools))
    results: list[CheckResult] = [
        *inspection.checks,
        *confirmed,
        *([stability] if stability else []),
    ]
    # Every family that produced a result belongs in the scope, so derive it from the results.
    present = {c.check_id.split(":", 1)[0] for c in results}
    scope = [*CHECK_SCOPE, *sorted(present - set(CHECK_SCOPE))]
    result = assemble_result(
        target=target,
        profile=None,
        scope_name="auto_execution",
        check_scope=scope,
        results=results,
        traces=[inspection.trace],
        evidence=evidence,
        tools_inspected=inspection.tools_inspected,
        tools_exercised=exercised,
        rpc_used=rpc_used,
        capture_used=capture_used,
        started=started,
        extra={
            "coverage": coverage(
                [
                    *traces,
                    *(
                        ToolTrace(
                            tool["name"], tool, note=f"beyond the {MAX_TOOLS}-tool scan limit"
                        )
                        for tool in omitted
                    ),
                ]
            ),
            "unconfirmed": [item.model_dump(mode="json") for item in unconfirmed],
            **({"controls": _sandbox_controls(sandbox, beacon is not None)} if sandbox else {}),
        },
    )
    for item in result["findings"]:
        item["reproduction"] = (
            f"falter repro <bundle> {item['fingerprint'][:16]} --trust-target"
            if item["check_id"].startswith(CONFIRMABLE) and item["tool"] in by_name
            else None
        )
    trace_document = {
        "schema_version": "1",
        "tier": "auto",
        "canary": canary,
        "cases": [asdict(inspection.trace)],
        "tools": [asdict(item) for item in traces],
        "reruns": {name: [asdict(item) for item in runs] for name, runs in reruns.items()},
    }
    return write_bundle(
        output,
        target,
        None,
        result,
        {} if sandbox else command_hashes(target),
        trace_document,
        {"auto": {"setup": setup.model_dump(mode="json"), **_sandbox_replay(sandbox, recipe)}},
    )
