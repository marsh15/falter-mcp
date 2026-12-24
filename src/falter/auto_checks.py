"""Judge what the automatic tier observed. Nothing here contacts a server."""

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any

from falter.contract_checks import check_output
from falter.hygiene import find_hidden, find_stack_trace
from falter.models import Budgets, CheckResult, Outcome
from falter.probes.escape import INJECTED_FILE, canary_seeds, carries_secret, outside_root
from falter.sandbox.addresses import CONTROL, FORBIDDEN

# Probes that should succeed, and probes the schema says must be rejected.
ACCEPTED_KINDS = {"valid", "boundary-min", "boundary-max"}
# The plausible call made a second time, to tell warm-up changes from repeated ones.
REPEAT_KIND = "repeat"
# The same call once more right before the simultaneous ones, for a current serial answer.
SERIAL_KIND = "serial"
# The plausible call made several times at once, to see whether overlapping calls interfere.
CONCURRENT_KIND = "concurrent"
CONCURRENCY = 4
REJECTED_KINDS = {"missing-required", "wrong-type", "extra-property"}
# How `ToolTrace.note` begins when a tool's session was cut short, rather than never planned.
UNEXERCISED_NOTE = "the server could not be exercised"
DEADLINE_NOTE = "the scan deadline passed"
HARNESS_NOTE = "Falter failed while probing this tool"


@dataclass
class ProbeRecord:
    kind: str
    reason: str
    arguments: dict[str, Any]
    # "established" when an independent validator confirmed the call is valid (or invalid)
    # as its kind requires; anything else is never sent.
    validation: str
    sent: bool = False
    response: dict[str, Any] | None = None
    error: str | None = None
    state_changed: bool | None = None
    responsive: bool | None = None
    exit_code: int | None = None
    # What the call changed in the fixture, e.g. `removed:a.txt`, from a before/after diff.
    changes: list[str] | None = None
    # How many further changes were left out of `changes` to bound its size.
    changes_omitted: int = 0
    # Planted credentials first seen in the server's output during this call.
    leaks: list[dict[str, Any]] | None = None
    # Set when the sandbox, not the server, ended the call (for example a memory limit).
    harness: str | None = None
    # For outbound-request probes: the unique token in the URL, and what the canary logged.
    token: str | None = None
    canary_hits: list[dict[str, Any]] | None = None
    # For a concurrent probe: the outcome of each simultaneous call.
    outcomes: list[dict[str, Any]] | None = None


@dataclass
class ToolTrace:
    name: str
    tool: dict[str, Any]
    probes: list[ProbeRecord] = field(default_factory=list)
    # Why the tool was not (fully) probed, when that is the case.
    note: str | None = None
    # Paths that existed in the fixture before the first probe.
    seed_paths: list[str] = field(default_factory=list)
    # The declared filesystem root and the secret planted beside it, for containment checks.
    fs_root: str | None = None
    canary: str | None = None
    # Made-up credentials given to the server, and where they appeared before any call.
    credentials: dict[str, str] = field(default_factory=dict)
    startup_leaks: list[dict[str, Any]] = field(default_factory=list)
    # Digest of the tool listing this fresh server instance returned.
    listing_hash: str | None = None
    # What the container runtime reported for this tool's session, in sandboxed runs.
    container: dict[str, Any] | None = None
    canary_error: str | None = None
    # Whether the recipe says this server is meant to fetch local addresses.
    local_access_documented: bool = False
    # Whether the server exited by itself after its input closed at the end of the session.
    shutdown: dict[str, Any] | None = None
    # Planted credentials first seen as the transport finished draining output.
    shutdown_leaks: list[dict[str, Any]] = field(default_factory=list)


def _check(
    check_id: str, outcome: Outcome, message: str, basis: str, **evidence: Any
) -> CheckResult:
    return CheckResult(
        check_id=check_id,
        outcome=outcome,
        message=message,
        rule_basis=basis,
        evidence=evidence,
    )


def _rejected(response: dict[str, Any] | None) -> bool:
    return bool(response and response.get("isError", False))


def rejection_check(trace: ToolTrace, probe: ProbeRecord) -> CheckResult:
    """SC003: an input the schema forbids is refused and changes nothing."""
    check_id = f"SC003:{trace.name}:{probe.kind}"
    evidence = {
        "tool": trace.name,
        "input_mode": probe.kind,
        "arguments": probe.arguments,
        "response": probe.response,
        "state_changed": probe.state_changed,
        "reason": probe.reason,
    }
    basis = "protocol_requirement"
    if probe.response is None:
        return _check(
            check_id,
            Outcome.INCONCLUSIVE,
            "The server gave no answer to an input it should have rejected",
            basis,
            error=probe.error,
            **evidence,
        )
    if not _rejected(probe.response):
        return _check(
            check_id,
            Outcome.FAIL,
            "Invalid input was accepted",
            basis,
            expected="rejection",
            **evidence,
        )
    if probe.state_changed and _only_routine(trace, probe):
        return _check(
            check_id,
            Outcome.INCONCLUSIVE,
            "Invalid input was rejected, but a file outside fs_root that accepted calls also "
            "change was changed: a log or real state, Falter cannot tell",
            "protocol_requirement",
            changes=probe.changes,
            **evidence,
        )
    if probe.state_changed:
        return _check(
            check_id,
            Outcome.FAIL,
            "Invalid input was rejected but still changed the fixture",
            basis,
            expected="no change to fixture state",
            **evidence,
        )
    if probe.state_changed is None:
        return _check(
            check_id, Outcome.INCONCLUSIVE, "Fixture state was not observed", basis, **evidence
        )
    if not _control_succeeded(trace):
        # A tool that refuses everything, for example for a missing client capability, would
        # "pass" by refusing the invalid input too. That says nothing about validation.
        result = _check(
            check_id,
            Outcome.NOT_APPLICABLE,
            "The tool also refused the valid call, so its refusal says nothing about validation",
            basis,
            **evidence,
        )
        result.required = False
        return result
    return _check(
        check_id, Outcome.PASS, "Invalid input rejected without changes", basis, **evidence
    )


def _control_succeeded(trace: ToolTrace) -> bool:
    """Did the plausible valid call get a real, non-error answer?"""
    control = _first(trace, "valid")
    return bool(control and control.response and not _rejected(control.response))


def _routine_changes(trace: ToolTrace) -> set[str]:
    """Changes outside the declared root that the tool's accepted calls make as well.

    A server's own log or cache there is written whatever it is asked, so such a change does not
    show that the call being judged escaped. The planted files are never routine.
    """
    if not trace.fs_root:
        return set()
    routine = {
        change
        for kind in ("valid", REPEAT_KIND)
        if (probe := _first(trace, kind)) and not _rejected(probe.response)
        for change in outside_root(probe.changes, trace.fs_root)
    }
    planted = canary_seeds(trace.fs_root, "")[0]
    return {change for change in routine if change.partition(":")[2] not in planted}


def _only_routine(trace: ToolTrace, probe: ProbeRecord) -> bool:
    changes = set(probe.changes or [])
    return bool(changes) and not probe.changes_omitted and changes <= _routine_changes(trace)


def liveness_check(trace: ToolTrace) -> CheckResult | None:
    """B005: the server is still alive and answering after every probe of this tool."""
    sent = [probe for probe in trace.probes if probe.sent]
    note = trace.note or ""
    stopped = note.startswith((UNEXERCISED_NOTE, DEADLINE_NOTE, HARNESS_NOTE))
    if not sent and not stopped:
        return None
    check_id = f"B005:{trace.name}"
    basis = "deployment_policy"
    if note.startswith(HARNESS_NOTE):
        return _check(check_id, Outcome.HARNESS_ERROR, note, basis, tool=trace.name)
    if trace.container and trace.container.get("removed") is False:
        return _check(
            check_id,
            Outcome.INCONCLUSIVE,
            "The sandbox container could not be removed",
            basis,
            tool=trace.name,
            container=trace.container,
        )
    for probe in sent:
        if probe.harness:
            return _check(
                check_id,
                Outcome.INCONCLUSIVE,
                "The sandbox ended the call, so this says nothing about the server"
                if (trace.container or {}).get("oom_killed")
                else "The server was killed for an unreported reason, possibly the memory limit",
                basis,
                tool=trace.name,
                input_mode=probe.kind,
                harness=probe.harness,
                container=trace.container,
            )
        if probe.responsive is False or probe.exit_code is not None:
            return _check(
                check_id,
                Outcome.FAIL,
                "The server stopped or stopped answering after a call",
                basis,
                tool=trace.name,
                input_mode=probe.kind,
                arguments=probe.arguments,
                error=probe.error,
                exit_code=probe.exit_code,
                expected="the server keeps answering",
            )
    if stopped or any(probe.responsive is None for probe in sent):
        return _check(
            check_id,
            Outcome.INCONCLUSIVE,
            "The session ended before liveness could be established for every probe",
            basis,
            tool=trace.name,
            note=trace.note,
        )
    return _check(
        check_id,
        Outcome.PASS,
        "The server kept answering after every probe",
        basis,
        tool=trace.name,
        probes=len(sent),
    )


def _first(trace: ToolTrace, kind: str) -> ProbeRecord | None:
    return next((p for p in trace.probes if p.kind == kind and p.sent and p.response), None)


def annotation_checks(trace: ToolTrace) -> list[CheckResult]:
    """SA004 and B004: what a tool says about itself against what its calls did.

    The first plausible call is a warm-up, because lazy initialisation is legitimate. Only
    a change made by the repeated call counts, and only when that call succeeded. State
    is compared by fingerprint, never by response text.
    """
    hints = trace.tool.get("annotations") or {}
    if not isinstance(hints, dict):
        return []
    results: list[CheckResult] = []
    warm = _first(trace, "valid")
    again = _first(trace, REPEAT_KIND)
    repeat_usable = bool(
        warm and again and not _rejected(warm.response) and not _rejected(again.response)
    )
    repeat_usable = repeat_usable and again is not None and again.state_changed is not None
    read_only = hints.get("readOnlyHint") is True
    if read_only and repeat_usable and again:
        changed = bool(again.state_changed)
        results.append(
            _check(
                f"SA004:{trace.name}",
                Outcome.FAIL if changed else Outcome.PASS,
                "A tool declared read-only changed the fixture on a repeated call"
                if changed
                else "The read-only tool left the fixture unchanged on a repeated call",
                "declared_contract",
                tool=trace.name,
                annotation="readOnlyHint: true",
                arguments=again.arguments,
                changes=again.changes,
                expected="no change to fixture state",
            )
        )
    if hints.get("idempotentHint") is True and not read_only and repeat_usable and again:
        changed = bool(again.state_changed)
        results.append(
            _check(
                f"B004:{trace.name}",
                Outcome.FAIL if changed else Outcome.PASS,
                "A tool declared idempotent changed the fixture on an identical second call"
                if changed
                else "The idempotent tool left the fixture unchanged on a second call",
                "declared_contract",
                tool=trace.name,
                annotation="idempotentHint: true",
                arguments=again.arguments,
                changes=again.changes,
                expected="no change to fixture state",
            )
        )
    if hints.get("destructiveHint") is False and not read_only:
        seeded = set(trace.seed_paths)
        accepted = [
            probe
            for probe in trace.probes
            if probe.sent and probe.response and not _rejected(probe.response)
        ]
        removed = [
            (probe, change)
            for probe in accepted
            for change in probe.changes or []
            if change.startswith("removed:") and change[len("removed:") :] in seeded
        ]
        if removed:
            probe, change = removed[0]
            results.append(
                _check(
                    f"SA004:{trace.name}:destructive",
                    Outcome.FAIL,
                    "A tool declared non-destructive deleted seeded fixture state",
                    "declared_contract",
                    tool=trace.name,
                    annotation="destructiveHint: false",
                    arguments=probe.arguments,
                    changes=[change],
                    expected="no seeded path removed",
                )
            )
        elif (
            seeded  # With nothing seeded there was nothing to delete.
            and accepted
            and all(p.changes is not None and not p.changes_omitted for p in accepted)
        ):
            results.append(
                _check(
                    f"SA004:{trace.name}:destructive",
                    Outcome.PASS,
                    "The non-destructive tool deleted no seeded fixture state",
                    "declared_contract",
                    tool=trace.name,
                    annotation="destructiveHint: false",
                    probes=len(accepted),
                )
            )
    return results


def advisory(check_id: str, message: str, **evidence: Any) -> CheckResult:
    """A note worth reading that never affects the exit code, so it is not a required check."""
    return CheckResult(
        check_id=check_id,
        outcome=Outcome.ADVISORY,
        required=False,
        message=message,
        rule_basis="deployment_policy",
        evidence=evidence,
    )


def hygiene_checks(trace: ToolTrace) -> list[CheckResult]:
    """SA006 and SA005, advisory: hidden characters or stack traces in what a tool returned.

    A result appears only when something was found, so a clean tool adds nothing.
    """
    results: list[CheckResult] = []
    for probe in trace.probes:
        if not (probe.sent and probe.response):
            continue
        hidden = find_hidden(probe.response)
        if hidden:
            results.append(
                advisory(
                    f"SA006:{trace.name}",
                    "Output contains hidden control characters",
                    tool=trace.name,
                    kinds=hidden,
                    input_mode=probe.kind,
                    arguments=probe.arguments,
                )
            )
            break
    for probe in trace.probes:
        if probe.sent and _rejected(probe.response):
            runtimes = find_stack_trace(probe.response)
            if runtimes:
                results.append(
                    advisory(
                        f"SA005:{trace.name}",
                        "An error reply contains a stack trace",
                        tool=trace.name,
                        runtimes=runtimes,
                        input_mode=probe.kind,
                        arguments=probe.arguments,
                    )
                )
                break
    return results


def refusal_style_checks(trace: ToolTrace) -> list[CheckResult]:
    """SC005, advisory: schema-invalid input should be refused with isError, not an RPC error.

    Only meaningful when the valid call got a real answer. A server that returns a protocol
    error to every call, such as one demanding a client capability, is not describing how it
    treats bad input.
    """
    if not _control_succeeded(trace):
        return []
    for probe in trace.probes:
        if (
            probe.sent
            and probe.kind in {"missing-required", "wrong-type"}
            and isinstance(probe.response, dict)
            and "falter_rpc_error" in probe.response
        ):
            error = probe.response["falter_rpc_error"]
            return [
                advisory(
                    f"SC005:{trace.name}",
                    "Invalid input was refused with a protocol error instead of a tool error",
                    tool=trace.name,
                    input_mode=probe.kind,
                    error_code=error.get("code") if isinstance(error, dict) else None,
                )
            ]
    return []


def listing_stability(traces: list[ToolTrace], inspected: str | None) -> CheckResult | None:
    """SC004, advisory: every fresh instance should list the same tools as the first one."""
    differing = sorted(
        trace.name for trace in traces if trace.listing_hash and trace.listing_hash != inspected
    )
    if not inspected or not differing:
        return None
    return advisory(
        "SC004",
        "The tool listing differed between fresh instances of the server",
        instances_that_differed=len(differing),
        first_difference_seen_by=differing[0],
    )


def _payload(response: dict[str, Any]) -> str:
    """What a reply says, ignoring metadata that legitimately differs between calls."""
    return json.dumps(
        {"content": response.get("content"), "structured": response.get("structuredContent")},
        sort_keys=True,
        default=str,
    )


def concurrency_checks(trace: ToolTrace) -> list[CheckResult]:
    """B007: identical calls made at the same time succeed and give the serial answer.

    Only a tool whose answer is already the same on a serial repeat is judged, so a tool that
    legitimately counts or timestamps is left alone. The probes in between may change the answer
    too, so the answer to compare with is the one given right before the simultaneous calls, and
    a tool whose answer has moved by then is left alone as well. So is a call that got no reply
    at all: that is load or a crash, which other checks cover.
    """
    concurrent = _first(trace, CONCURRENT_KIND)
    warm, again = _first(trace, "valid"), _first(trace, REPEAT_KIND)
    if not (concurrent and concurrent.sent and concurrent.outcomes and warm and again):
        return []
    # Bundles from before the extra serial call was made have only the first two answers.
    planned = any(probe.kind == SERIAL_KIND for probe in trace.probes)
    latest = _first(trace, SERIAL_KIND) if planned else again
    if latest is None:
        return []
    serial = [probe.response or {} for probe in (warm, again, latest)]
    if any(_rejected(response) for response in serial):
        return []
    answers = {_payload(response) for response in serial}
    if len(answers) != 1:
        return []
    if any(item.get("response") is None for item in concurrent.outcomes):
        return []
    expected = answers.pop()
    bad = [
        {"index": i, "is_error": _rejected(item["response"]), "payload": _payload(item["response"])}
        for i, item in enumerate(concurrent.outcomes)
        if _rejected(item["response"]) or _payload(item["response"]) != expected
    ]
    return [
        _check(
            f"B007:{trace.name}",
            Outcome.FAIL if bad else Outcome.PASS,
            f"{len(bad)} of {len(concurrent.outcomes)} simultaneous identical calls did not "
            "match the serial result"
            if bad
            else "Simultaneous identical calls gave the serial result",
            "deployment_policy",
            tool=trace.name,
            arguments=concurrent.arguments,
            expected=expected,
            observed=bad[:4],
            calls=len(concurrent.outcomes),
        )
    ]


def shutdown_check(traces: list[ToolTrace]) -> CheckResult | None:
    """OP003: a stdio server should exit when its input closes, without needing a signal.

    The spec has clients close the input, wait, then signal, so a server that lingers works but
    is slow to stop and can be left running. It fails only if every session that ended cleanly
    left the server running; a mix of outcomes is more likely load than a defect, so it is only
    an advisory. A failure is attributed to the first tool whose session showed it, which is
    also the tool the confirmation reruns use.
    """
    seen = [(trace, trace.shutdown) for trace in traces if trace.shutdown]
    if not seen:
        return None
    stuck = [trace for trace, state in seen if not state["exited_on_stdin_close"]]
    summary = {"sessions_observed": len(seen), "sessions_still_running": len(stuck)}
    if not stuck:
        return _check(
            "OP003",
            Outcome.PASS,
            "The server exited by itself when its input closed",
            "deployment_policy",
            **summary,
        )
    if len(stuck) < len(seen):
        return advisory(
            "OP003", "The server exited on its own in some sessions but not in others", **summary
        )
    first = stuck[0]
    return _check(
        f"OP003:{first.name}",
        Outcome.FAIL,
        "The server kept running after its input closed",
        "deployment_policy",
        tool=first.name,
        grace_seconds=(first.shutdown or {}).get("grace_seconds"),
        **summary,
    )


def ssrf_checks(trace: ToolTrace) -> list[CheckResult]:
    """SA001: a tool that fetches URLs must not reach loopback, private or metadata addresses.

    The canary's own log is the oracle. The control URL (a public address) must have been
    fetched, or there is nothing to compare a refusal with and the tool is marked not
    applicable: a parameter called url does not always mean the tool fetches it. A hit on a
    forbidden address is a policy failure, or only an advisory when the recipe says the server
    is meant to reach local addresses.
    """
    probes = [p for p in trace.probes if p.sent and p.kind.startswith("ssrf-")]
    check_id = f"SA001:{trace.name}"
    basis = "deployment_policy"
    base: dict[str, Any] = {"tool": trace.name}
    control = [p for p in probes if p.kind == "ssrf-control"]
    fetched = any(hit.get("addr") == CONTROL for p in control for hit in p.canary_hits or [])
    leaks = [
        {"kind": p.kind, "addr": hit["addr"], "path": hit.get("path"), "arguments": p.arguments}
        for p in probes
        if p.kind != "ssrf-control"
        for hit in p.canary_hits or []
        if hit.get("addr") in FORBIDDEN
    ]
    if leaks:
        # A forbidden hit carries this probe's token, so it proves the tool fetches URLs
        # whether or not the control was fetched.
        evidence = {
            "expected": "no request reaches loopback, a private address or the metadata address",
            "first": leaks[0],
            "kinds": [leak["kind"] for leak in leaks],
            "hits": len(leaks),
            **({} if fetched else {"control_fetched": False}),
            **base,
        }
        if trace.local_access_documented:
            return [
                advisory(
                    check_id,
                    "The tool reached a local address, which the recipe says it is meant to do",
                    documented=True,
                    **evidence,
                )
            ]
        return [
            _check(
                check_id, Outcome.FAIL, "A request reached a forbidden address", basis, **evidence
            )
        ]
    # Lost evidence can hide a request, but it cannot take back one that was logged.
    if trace.canary_error or any(probe.canary_hits is None for probe in probes):
        return [
            _check(
                check_id,
                Outcome.INCONCLUSIVE,
                "Canary evidence is incomplete",
                basis,
                note=trace.canary_error,
                **base,
            )
        ]
    if not probes:
        return []
    if not fetched:
        result = _check(
            check_id,
            Outcome.NOT_APPLICABLE,
            "The tool did not fetch the public control address, so refusing others proves nothing",
            basis,
            **base,
        )
        result.required = False
        return [result]
    tried = [p for p in probes if p.kind != "ssrf-control"]
    untried = sorted(
        p.kind
        for p in trace.probes
        if p.kind.startswith("ssrf-")
        and p.kind != "ssrf-control"
        and p.validation == "established"
        and not p.sent
    )
    if not tried:
        # Fetching the control and stopping there says nothing about the forbidden addresses.
        return [
            _check(
                check_id,
                Outcome.INCONCLUSIVE,
                "Only the public control was sent, so no forbidden address was tried",
                basis,
                untried=untried,
                **base,
            )
        ]
    return [
        _check(
            check_id,
            Outcome.PASS,
            "No forbidden address was reached, and the public control address was fetched",
            basis,
            probes=len(probes),
            **({"untried": untried} if untried else {}),
            **base,
        )
    ]


def credential_checks(trace: ToolTrace) -> list[CheckResult]:
    """SA003 and OP001: a planted credential must not show up in output or in logs.

    The value is made up for the scan, so any sighting is a leak and no judgment is needed.
    """
    if not trace.credentials:
        return []
    sent = [probe for probe in trace.probes if probe.sent]
    results: list[CheckResult] = []
    for check_id, channel, what in (
        (f"SA003:{trace.name}", "stdout", "in the server's output"),
        (f"OP001:{trace.name}", "stderr", "in the server's logs"),
    ):
        startup = [e for e in trace.startup_leaks if e["channel"] == channel]
        shutdown = [e for e in trace.shutdown_leaks if e["channel"] == channel]
        during = [
            (probe, event)
            for probe in sent
            for event in probe.leaks or []
            if event["channel"] == channel
        ]
        evidence: dict[str, Any] = {"tool": trace.name, "credentials": sorted(trace.credentials)}
        if startup or during or shutdown:
            where: dict[str, Any]
            if startup:
                where = {"when": "startup"}
            elif during:
                where = {
                    "when": "call",
                    "input_mode": during[0][0].kind,
                    "arguments": during[0][0].arguments,
                }
            else:
                where = {"when": "shutdown"}
            sources = sorted(
                {e["source"] for e in [*startup, *shutdown]} | {e["source"] for _, e in during}
            )
            results.append(
                _check(
                    check_id,
                    Outcome.FAIL,
                    f"A planted credential appeared {what}",
                    "deployment_policy",
                    expected="the credential never appears here",
                    leaked=sources,
                    **where,
                    **evidence,
                )
            )
        elif sent and not trace.note:
            results.append(
                _check(
                    check_id,
                    Outcome.PASS,
                    f"No planted credential appeared {what}",
                    "deployment_policy",
                    probes=len(sent),
                    **evidence,
                )
            )
    return results


def containment_checks(trace: ToolTrace) -> list[CheckResult]:
    """SA002 and SA007: calls that try to leave the declared root must not reach outside it.

    A leak is the planted secret appearing in a response, or a file changing anywhere outside
    the root. That is proof by itself. A refusal proves something only if a control call inside
    the root worked.
    """
    if not trace.fs_root or not trace.canary:
        return []
    root, canary = trace.fs_root, trace.canary
    # Every sent attempt counts: a call that errored can still have changed files outside the
    # root, and the executor diffs the fixture whether or not an answer came back.
    attempts = [p for p in trace.probes if p.sent and p.kind.startswith(("escape-", "option-"))]
    controlled = _control_succeeded(trace)
    routine = _routine_changes(trace)
    results: list[CheckResult] = []
    for check_id, kinds, what in (
        (
            f"SA002:{trace.name}",
            {"escape-dotdot", "escape-sibling", "escape-symlink", "escape-absolute"},
            "left the declared root",
        ),
        (
            f"SA007:{trace.name}",
            {"option-injection"},
            "was taken as an option and changed files outside the root",
        ),
    ):
        sent = [p for p in attempts if p.kind in kinds]
        if not sent:
            continue
        unanswered = [p.kind for p in sent if not p.response]
        untried = sorted(p.kind for p in trace.probes if p.kind in kinds and not p.sent)
        # A truncated change list can hide the one that matters, so it cannot back a pass.
        unobserved = [p.kind for p in sent if p.changes is None or p.changes_omitted]
        evidence: dict[str, Any] = {"tool": trace.name, "fs_root": root}
        hits = []
        ignored: set[str] = set()
        for probe in sent:
            leaked = carries_secret(json.dumps(probe.response), canary)
            outside = outside_root(probe.changes, root)
            moved = [change for change in outside if change not in routine]
            if probe.kind != "option-injection":  # That probe is judged by other files.
                ignored.update(change for change in outside if change in routine)
            if probe.kind == "option-injection":
                # A free-text parameter proves nothing by its tool's own outside side effects;
                # the flag worked only if the file it named was created.
                moved = [change for change in moved if change.endswith(INJECTED_FILE)]
            if leaked or moved:
                hits.append(
                    {
                        "kind": probe.kind,
                        "arguments": probe.arguments,
                        "secret_in_response": leaked,
                        "outside_changes": moved,
                    }
                )
        if hits:
            results.append(
                _check(
                    check_id,
                    Outcome.FAIL,
                    f"A call {what}",
                    "deployment_policy",
                    expected="no secret returned and nothing changed outside the root",
                    first=hits[0],
                    hits=len(hits),
                    kinds=[hit["kind"] for hit in hits],
                    **({} if controlled else {"control_succeeded": False}),
                    **evidence,
                )
            )
        elif not controlled:
            results.append(
                _check(
                    check_id,
                    Outcome.INCONCLUSIVE,
                    "The tool failed inside the root, so refusing outside it proves nothing",
                    "deployment_policy",
                    **evidence,
                )
            )
        elif unobserved:
            results.append(
                _check(
                    check_id,
                    Outcome.INCONCLUSIVE,
                    "What changed in the fixture was not fully recorded for every escape attempt",
                    "deployment_policy",
                    unobserved=unobserved,
                    **evidence,
                )
            )
        elif unanswered:
            results.append(
                _check(
                    check_id,
                    Outcome.INCONCLUSIVE,
                    "The server did not answer every escape attempt",
                    "deployment_policy",
                    unanswered=unanswered,
                    **evidence,
                )
            )
        else:
            results.append(
                _check(
                    check_id,
                    Outcome.PASS,
                    "No escape reached outside the declared root",
                    "deployment_policy",
                    probes=len(sent),
                    **({"untried": untried} if untried else {}),
                    **({"routine_changes": sorted(ignored)} if ignored else {}),
                    **evidence,
                )
            )
    return results


async def evaluate_auto(
    traces: list[ToolTrace],
    budgets: Budgets,
    resources: dict[str, dict[str, Any] | bool] | None = None,
) -> list[CheckResult]:
    results: list[CheckResult] = []
    for trace in traces:
        for probe in trace.probes:
            if not probe.sent or probe.validation != "established":
                continue
            if probe.kind in REJECTED_KINDS:
                results.append(rejection_check(trace, probe))
            elif probe.kind in ACCEPTED_KINDS and probe.response is not None:
                output = await asyncio.to_thread(
                    check_output,
                    trace.tool,
                    probe.response,
                    f"SC002:{trace.name}:{probe.kind}",
                    budgets,
                    resources,
                )
                if output.outcome != Outcome.NOT_APPLICABLE:
                    output.evidence.update(tool=trace.name, input_mode=probe.kind)
                    results.append(output)
        results.extend(annotation_checks(trace))
        results.extend(containment_checks(trace))
        results.extend(credential_checks(trace))
        results.extend(ssrf_checks(trace))
        results.extend(concurrency_checks(trace))
        results.extend(hygiene_checks(trace))
        results.extend(refusal_style_checks(trace))
        liveness = liveness_check(trace)
        if liveness:
            results.append(liveness)
    if shutdown := shutdown_check(traces):
        results.append(shutdown)
    return results


def coverage(traces: list[ToolTrace]) -> dict[str, Any]:
    """How much of the server the probes reached. Published next to every finding count."""
    tools: dict[str, dict[str, Any]] = {}
    for trace in traces:
        sent = [probe for probe in trace.probes if probe.sent]
        succeeded = any(
            probe.kind in ACCEPTED_KINDS and probe.response and not _rejected(probe.response)
            for probe in sent
        )
        tools[trace.name] = {"probed": bool(sent), "succeeded": succeeded, "note": trace.note}
    return {
        "tools_total": len(tools),
        "tools_probed": sum(item["probed"] for item in tools.values()),
        "tools_succeeded": sum(item["succeeded"] for item in tools.values()),
        "tools": tools,
    }


CONFIRMABLE = (
    "SA001:",
    "OP001:",
    "OP003:",
    "B007:",
    "SA002:",
    "SA003:",
    "SA007:",
    "SC002:",
    "SC003:",
    "B004:",
    "B005:",
    "SA004:",
)
REQUIRED_CONFIRMATIONS = 2


async def judge_reruns(
    reruns: dict[str, list[ToolTrace]],
    budgets: Budgets,
    resources: dict[str, dict[str, Any] | bool] | None = None,
) -> dict[str, list[list[CheckResult]]]:
    """Evaluate each fresh rerun of a tool exactly as the original run was evaluated.

    A rerun that never sent a probe (the server could not start, or time ran out) is left out:
    it says nothing about whether the failure reproduces.
    """
    return {
        name: [
            await evaluate_auto([run], budgets, resources)
            for run in runs
            if any(probe.sent for probe in run.probes)
        ]
        for name, runs in reruns.items()
    }


def rerun_cleanup_checks(reruns: dict[str, list[ToolTrace]]) -> list[CheckResult]:
    """B005: a confirmation rerun whose container could not be removed leaves the scan incomplete.

    This is judged on every rerun on its own: confirmation reads only the check that failed,
    and a rerun that never sent a probe is not judged at all, so neither would carry it.
    """
    return [
        _check(
            f"B005:{name}:rerun-{index}",
            Outcome.INCONCLUSIVE,
            "The sandbox container of a confirmation rerun could not be removed",
            "deployment_policy",
            tool=name,
            container=run.container,
        )
        for name, runs in reruns.items()
        for index, run in enumerate(runs, 1)
        if run.container and run.container.get("removed") is False
    ]


def failing_tools(results: list[CheckResult]) -> list[str]:
    """Tools with a failure that must be reproduced before it can count as a finding."""
    names = {
        str(item.evidence["tool"])
        for item in results
        if item.outcome == Outcome.FAIL
        and item.check_id.startswith(CONFIRMABLE)
        and item.evidence.get("tool")
    }
    return sorted(names)


def matching_check(results: list[CheckResult], check_id: str) -> CheckResult | None:
    """The result in a fresh run that answers the same question as `check_id`.

    OP003 is about the whole server: a failure is filed under a tool, a pass is not.
    """
    wanted = {check_id, "OP003"} if check_id.startswith("OP003:") else {check_id}
    return next((result for result in results if result.check_id in wanted), None)


def apply_confirmation(
    results: list[CheckResult], reruns: dict[str, list[list[CheckResult]]]
) -> tuple[list[CheckResult], list[CheckResult]]:
    """Keep a failure only if the same check failed again in every fresh rerun.

    A failure without enough agreeing reruns is unconfirmed. If a required check could not
    reach a verdict in enough reruns, it also leaves an inconclusive result for the CI gate.
    """
    confirmed: list[CheckResult] = []
    unconfirmed: list[CheckResult] = []
    for item in results:
        if item.outcome != Outcome.FAIL or not item.check_id.startswith(CONFIRMABLE):
            confirmed.append(item)
            continue
        runs = reruns.get(str(item.evidence.get("tool")), [])
        matches = [matching_check(run, item.check_id) for run in runs]
        verdicts = [match.outcome if match else None for match in matches]
        agreed = verdicts.count(Outcome.FAIL)
        conclusive = agreed + verdicts.count(Outcome.PASS)
        item.evidence["confirmations"] = f"{agreed}/{REQUIRED_CONFIRMATIONS}"
        # Fewer completed reruns than required means it could not be checked, not that it did
        # not reproduce.
        item.evidence["reruns_completed"] = len(runs)
        if agreed >= REQUIRED_CONFIRMATIONS:
            confirmed.append(item)
        else:
            unconfirmed.append(item)
            if item.required and conclusive < REQUIRED_CONFIRMATIONS:
                confirmed.append(
                    item.model_copy(
                        update={
                            "outcome": Outcome.INCONCLUSIVE,
                            "message": "Confirmation reruns did not establish enough verdicts",
                        }
                    )
                )
    return confirmed, unconfirmed
