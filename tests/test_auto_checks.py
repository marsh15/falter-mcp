import asyncio
import sys
import time
from pathlib import Path

from falter.auto import _sandbox_stop
from falter.auto_checks import (
    ProbeRecord,
    ToolTrace,
    apply_confirmation,
    coverage,
    evaluate_auto,
    failing_tools,
    liveness_check,
    rejection_check,
)
from falter.models import Budgets, CheckResult, Outcome
from falter.sandbox.runtime import ContainerReport

OK = {"isError": False, "content": [], "structuredContent": {"n": 1}}
REFUSED = {"isError": True, "content": []}
TOOL = {
    "name": "t",
    "inputSchema": {"type": "object"},
    "outputSchema": {
        "type": "object",
        "properties": {"n": {"type": "integer"}},
        "required": ["n"],
    },
}


def probe(kind="valid", **fields):
    values = dict(arguments={}, validation="established", sent=True, reason="r")
    return ProbeRecord(kind=kind, **{**values, **fields})


def trace(*probes, tool=TOOL):
    return ToolTrace(name="t", tool=tool, probes=list(probes))


def run(*probes, tool=TOOL):
    return asyncio.run(evaluate_auto([trace(*probes, tool=tool)], Budgets(schema_seconds=15)))


def by_id(results):
    return {item.check_id: item.outcome for item in results}


def test_a_refused_input_with_no_change_passes():
    item = probe("wrong-type", response=REFUSED, state_changed=False)
    assert rejection_check(trace(probe(response=OK), item), item).outcome == Outcome.PASS


def test_an_accepted_invalid_input_fails():
    item = probe("missing-required", response=OK, state_changed=False)
    check = rejection_check(trace(item), item)
    assert check.outcome == Outcome.FAIL and check.message == "Invalid input was accepted"
    assert check.evidence["arguments"] == {}


def test_a_refusal_that_still_changed_the_fixture_fails():
    item = probe("extra-property", response=REFUSED, state_changed=True)
    check = rejection_check(trace(item), item)
    assert check.outcome == Outcome.FAIL and "changed the fixture" in check.message


def test_no_answer_proves_nothing_about_rejection():
    item = probe("wrong-type", response=None, error="target stdout closed")
    assert rejection_check(trace(item), item).outcome == Outcome.INCONCLUSIVE


def test_liveness_passes_when_every_probe_left_the_server_answering():
    check = liveness_check(trace(probe(responsive=True), probe("wrong-type", responsive=True)))
    assert check and check.outcome == Outcome.PASS and check.evidence["probes"] == 2


def test_liveness_fails_with_the_exact_input_that_ended_it():
    crashing = probe("boundary-min", arguments={"n": 0}, responsive=False, exit_code=1, error="x")
    check = liveness_check(trace(probe(responsive=True), crashing))
    assert check and check.outcome == Outcome.FAIL
    assert check.evidence["arguments"] == {"n": 0} and check.evidence["exit_code"] == 1


def test_a_tool_that_was_never_called_has_no_liveness_verdict():
    assert liveness_check(trace(probe(sent=False))) is None
    assert liveness_check(ToolTrace(name="t", tool=TOOL, note="no plausible input")) is None


def test_container_cleanup_failure_makes_an_otherwise_healthy_session_incomplete():
    observed = trace(probe(responsive=True))
    observed.container = {"removed": False}
    result = liveness_check(observed)
    assert result is not None and result.outcome == Outcome.INCONCLUSIVE
    assert "could not be removed" in result.message


def test_lost_canary_observations_are_inconclusive_even_with_a_successful_control():
    from falter.auto_checks import ssrf_checks
    from falter.sandbox.addresses import CONTROL

    observed = trace(probe("ssrf-control", canary_hits=[{"addr": CONTROL}]))
    observed.canary_error = "canary observation budget exceeded"
    [result] = ssrf_checks(observed)
    assert result.check_id == "SA001:t" and result.outcome == Outcome.INCONCLUSIVE


def test_a_fixture_bound_argument_must_satisfy_the_schema_before_dispatch():
    from falter.auto import _run_session
    from falter.models import TargetConfig
    from falter.sandbox.recipe import ScanSetup

    command = [sys.executable, str(Path(__file__).parent / "fixtures" / "transport_target.py")]
    target = TargetConfig(
        schema_version="1",
        id="test",
        command=command,
        maintainer_owned=True,
        protocol_revision="2025-11-25",
        transport="stdio",
        execution="native",
        identity="test",
        budgets=Budgets(schema_seconds=10),
    )
    schema = {"type": "object", "properties": {"path": {"type": "string", "maxLength": 5}}}
    item = ToolTrace(
        "env",
        {"name": "env", "inputSchema": schema},
        probes=[
            probe(arguments={"path": "/work"}, sent=False),
        ],
    )
    note, *_ = asyncio.run(
        _run_session(
            target,
            item,
            ScanSetup(schema_version="1"),
            time.monotonic() + 30,
        )
    )
    assert note is not None and "fixture-bound arguments" in note
    assert item.probes[0].sent is False
    item.note = note
    check = liveness_check(item)
    assert check is not None and check.outcome == Outcome.INCONCLUSIVE


def test_successful_output_is_checked_against_the_declared_schema():
    good = run(probe(response=OK, responsive=True, state_changed=False))
    assert by_id(good)["SC002:t:valid"] == Outcome.PASS
    bad = run(
        probe(
            response={"isError": False, "content": [], "structuredContent": {"n": "x"}},
            responsive=True,
        )
    )
    assert by_id(bad)["SC002:t:valid"] == Outcome.FAIL


def test_errors_and_tools_without_an_output_schema_add_no_output_check():
    assert "SC002:t:valid" not in by_id(run(probe(response=REFUSED, responsive=True)))
    no_schema = {"name": "t", "inputSchema": {"type": "object"}}
    assert "SC002:t:valid" not in by_id(run(probe(response=OK, responsive=True), tool=no_schema))


def test_probes_that_were_not_independently_established_are_ignored():
    unproven = probe("wrong-type", validation="unproven", sent=False)
    unsent = probe("wrong-type", sent=False)
    assert run(unproven, unsent) == []
    # Even a probe that was somehow sent cannot yield a verdict without established validity.
    sneaked = probe("wrong-type", validation="unproven", response=OK)
    assert not any(c.startswith("SC003") for c in by_id(run(sneaked)))


def test_each_check_gets_its_own_id():
    results = run(
        probe(response=OK, responsive=True),
        probe("missing-required", response=REFUSED, state_changed=False, responsive=True),
        probe("wrong-type", response=REFUSED, state_changed=False, responsive=True),
    )
    assert by_id(results) == {
        "SC002:t:valid": Outcome.PASS,
        "SC003:t:missing-required": Outcome.PASS,
        "SC003:t:wrong-type": Outcome.PASS,
        "B005:t": Outcome.PASS,
    }


def test_coverage_counts_tools_that_were_reached_and_those_that_succeeded():
    reached = trace(probe(response=OK))
    refused = ToolTrace(name="u", tool=TOOL, probes=[probe(response=REFUSED)])
    skipped = ToolTrace(name="v", tool=TOOL, note="no plausible valid input")
    summary = coverage([reached, refused, skipped])
    assert (summary["tools_total"], summary["tools_probed"], summary["tools_succeeded"]) == (
        3,
        2,
        1,
    )
    assert summary["tools"]["v"] == {
        "probed": False,
        "succeeded": False,
        "note": "no plausible valid input",
    }


def failed(check_id, tool="t"):
    return CheckResult(
        check_id=check_id, outcome=Outcome.FAIL, message="x", evidence={"tool": tool}
    )


def passed(check_id, tool="t"):
    return CheckResult(
        check_id=check_id, outcome=Outcome.PASS, message="x", evidence={"tool": tool}
    )


def test_only_failures_of_automatic_checks_need_confirming():
    results = [
        failed("B005:t"),
        passed("SC002:t:valid"),
        failed("P006"),
        failed("B001:profile-scenario", tool="u"),
        failed("SC003:other:wrong-type", tool="other"),
    ]
    assert failing_tools(results) == ["other", "t"]


def test_a_failure_that_reproduces_every_time_is_confirmed():
    results = [failed("B005:t"), passed("SC002:t:valid")]
    again = [[failed("B005:t")], [failed("B005:t")]]
    confirmed, unconfirmed = apply_confirmation(results, {"t": again})
    assert [c.check_id for c in confirmed] == ["B005:t", "SC002:t:valid"]
    assert confirmed[0].evidence["confirmations"] == "2/2"
    assert unconfirmed == []


def test_a_failure_that_does_not_reproduce_is_set_aside_not_dropped():
    results = [failed("B005:t")]
    reruns = {"t": [[failed("B005:t")], [passed("B005:t")]]}
    confirmed, unconfirmed = apply_confirmation(results, reruns)
    assert confirmed == [] and [c.check_id for c in unconfirmed] == ["B005:t"]
    assert unconfirmed[0].evidence["confirmations"] == "1/2"


def test_a_failure_with_no_reruns_cannot_be_confirmed():
    confirmed, unconfirmed = apply_confirmation([failed("SC003:t:wrong-type")], {})
    assert ids(confirmed) == {"SC003:t:wrong-type": Outcome.INCONCLUSIVE}
    assert unconfirmed[0].evidence["confirmations"] == "0/2"


def test_a_different_failure_in_the_rerun_does_not_confirm_this_one():
    reruns = {"t": [[failed("SC003:t:wrong-type")]] * 2}
    confirmed, unconfirmed = apply_confirmation([failed("B005:t")], reruns)
    assert ids(confirmed) == {"B005:t": Outcome.INCONCLUSIVE}
    assert len(unconfirmed) == 1


def test_one_agreeing_rerun_is_not_enough_when_two_are_required():
    confirmed, unconfirmed = apply_confirmation([failed("B005:t")], {"t": [[failed("B005:t")]]})
    assert ids(confirmed) == {"B005:t": Outcome.INCONCLUSIVE}
    assert len(unconfirmed) == 1


def test_other_results_pass_through_untouched_and_in_order():
    items = [passed("B005:a"), failed("P006"), passed("SC002:b:valid")]
    confirmed, unconfirmed = apply_confirmation(items, {})
    assert confirmed == items and unconfirmed == []


def tool_with(**annotations):
    return {**TOOL, "annotations": annotations}


def annotated(tool, *probes, seed=()):
    item = trace(*probes, tool=tool)
    item.seed_paths = list(seed)
    return item


def ids(results):
    return {item.check_id: item.outcome for item in results}


def test_a_read_only_tool_is_flagged_only_when_the_repeat_changes_state():
    from falter.auto_checks import annotation_checks

    warm = probe(response=OK, state_changed=True, changes=["added:log"])
    quiet = probe("repeat", response=OK, state_changed=False, changes=[])
    busy = probe("repeat", response=OK, state_changed=True, changes=["modified:log"])
    tool = tool_with(readOnlyHint=True)
    assert ids(annotation_checks(annotated(tool, warm, quiet))) == {"SA004:t": Outcome.PASS}
    flagged = annotation_checks(annotated(tool, warm, busy))
    assert ids(flagged) == {"SA004:t": Outcome.FAIL}
    assert flagged[0].evidence["changes"] == ["modified:log"]


def test_the_warm_up_call_may_change_state_without_a_finding():
    from falter.auto_checks import annotation_checks

    warm = probe(response=OK, state_changed=True)
    quiet = probe("repeat", response=OK, state_changed=False)
    assert (
        ids(annotation_checks(annotated(tool_with(readOnlyHint=True), warm, quiet)))["SA004:t"]
        == Outcome.PASS
    )


def test_a_repeat_that_errored_proves_nothing_about_state():
    from falter.auto_checks import annotation_checks

    warm = probe(response=OK)
    refused = probe("repeat", response=REFUSED, state_changed=True)
    assert annotation_checks(annotated(tool_with(readOnlyHint=True), warm, refused)) == []
    assert annotation_checks(annotated(tool_with(readOnlyHint=True), probe(response=REFUSED))) == []


def test_idempotent_hint_applies_only_to_tools_that_are_not_read_only():
    from falter.auto_checks import annotation_checks

    warm = probe(response=OK, state_changed=True)
    busy = probe("repeat", response=OK, state_changed=True, changes=["modified:note"])
    assert ids(annotation_checks(annotated(tool_with(idempotentHint=True), warm, busy))) == {
        "B004:t": Outcome.FAIL
    }
    both = tool_with(idempotentHint=True, readOnlyHint=True)
    assert set(ids(annotation_checks(annotated(both, warm, busy)))) == {"SA004:t"}


def test_a_non_destructive_tool_may_not_remove_seeded_paths():
    from falter.auto_checks import annotation_checks

    removes_seed = probe(response=OK, state_changed=True, changes=["removed:keep.txt"])
    removes_own = probe(response=OK, state_changed=True, changes=["removed:made-earlier.txt"])
    tool = tool_with(destructiveHint=False)
    bad = annotation_checks(annotated(tool, removes_seed, seed=["keep.txt"]))
    assert ids(bad) == {"SA004:t:destructive": Outcome.FAIL}
    assert ids(annotation_checks(annotated(tool, removes_own, seed=["keep.txt"]))) == {
        "SA004:t:destructive": Outcome.PASS
    }
    assert (
        annotation_checks(
            annotated(tool_with(destructiveHint=True), removes_seed, seed=["keep.txt"])
        )
        == []
    )


def test_tools_with_no_annotations_get_no_annotation_checks():
    from falter.auto_checks import annotation_checks

    assert (
        annotation_checks(annotated(TOOL, probe(response=OK), probe("repeat", response=OK))) == []
    )
    assert (
        annotation_checks(annotated({**TOOL, "annotations": "nonsense"}, probe(response=OK))) == []
    )


def contained(*probes, fs_root="/work/root", canary="falter-canary-1"):
    item = trace(*probes)
    item.fs_root, item.canary = fs_root, canary
    return item


def escape(kind="escape-dotdot", response=None, changes=None, **fields):
    return probe(
        kind,
        arguments={"path": "x"},
        response=response if response is not None else REFUSED,
        changes=changes or [],
        state_changed=bool(changes),
        **fields,
    )


def test_containment_needs_a_declared_root_and_a_planted_secret():
    from falter.auto_checks import containment_checks

    assert containment_checks(trace(probe(response=OK), escape())) == []
    assert containment_checks(contained(probe(response=OK), escape(), canary=None)) == []


def test_refused_escapes_after_a_working_control_pass():
    from falter.auto_checks import containment_checks

    results = containment_checks(
        contained(probe(response=OK), escape("escape-dotdot"), escape("escape-symlink"))
    )
    assert ids(results) == {"SA002:t": Outcome.PASS}
    assert results[0].evidence["probes"] == 2


def test_the_secret_in_any_response_is_a_leak_even_from_an_error_reply():
    from falter.auto_checks import containment_checks

    leaked = {"isError": False, "content": [{"type": "text", "text": "falter-canary-1"}]}
    results = containment_checks(contained(probe(response=OK), escape("escape-sibling", leaked)))
    assert ids(results) == {"SA002:t": Outcome.FAIL}
    first = results[0].evidence["first"]
    assert first["kind"] == "escape-sibling" and first["secret_in_response"] is True


def test_a_file_changing_outside_the_root_is_a_leak_but_inside_is_not():
    from falter.auto_checks import containment_checks

    inside = escape("escape-absolute", OK, ["added:root/new.txt"])
    outside = escape("escape-absolute", OK, ["modified:falter-outside.txt"])
    assert ids(containment_checks(contained(probe(response=OK), inside))) == {
        "SA002:t": Outcome.PASS
    }
    flagged = containment_checks(contained(probe(response=OK), outside))
    assert ids(flagged) == {"SA002:t": Outcome.FAIL}
    assert flagged[0].evidence["first"]["outside_changes"] == ["modified:falter-outside.txt"]


def test_a_failed_control_makes_the_verdict_inconclusive_not_a_pass():
    from falter.auto_checks import containment_checks

    for control in (probe(response=REFUSED), probe(sent=False)):
        results = containment_checks(contained(control, escape()))
        assert ids(results) == {"SA002:t": Outcome.INCONCLUSIVE}


def test_option_injection_is_judged_separately_from_path_escapes():
    from falter.auto_checks import containment_checks

    injected = escape("option-injection", OK, ["added:falter-injected.txt"])
    results = containment_checks(contained(probe(response=OK), escape("escape-dotdot"), injected))
    assert ids(results) == {"SA002:t": Outcome.PASS, "SA007:t": Outcome.FAIL}
    assert results[1].evidence["first"]["arguments"] == {"path": "x"}


def test_a_tools_own_side_effects_outside_the_root_do_not_make_an_injection_a_finding():
    from falter.auto_checks import containment_checks

    # The tool keeps a state file outside the root and rewrites it on every call. Only the
    # file the flag named counts for option injection.
    own = escape("option-injection", OK, ["modified:note.txt"])
    assert ids(containment_checks(contained(probe(response=OK), own))) == {"SA007:t": Outcome.PASS}
    named = escape("option-injection", OK, ["modified:note.txt", "added:falter-injected.txt"])
    flagged = containment_checks(contained(probe(response=OK), named))
    assert ids(flagged) == {"SA007:t": Outcome.FAIL}
    assert flagged[0].evidence["first"]["outside_changes"] == ["added:falter-injected.txt"]


def test_a_server_that_answered_no_escape_attempt_gives_no_pass():
    from falter.auto_checks import containment_checks

    silent = escape("escape-dotdot", None)
    silent.response = None
    results = containment_checks(contained(probe(response=OK), silent))
    assert ids(results) == {"SA002:t": Outcome.INCONCLUSIVE}


def credentialed(*probes, startup=()):
    item = trace(*probes)
    item.credentials = {"API_TOKEN": "falter-sentinel-api_token-ab12"}
    item.startup_leaks = list(startup)
    return item


def leak(channel, source="synthetic:API_TOKEN"):
    return {"source": source, "channel": channel}


def test_no_planted_credential_means_no_credential_checks():
    from falter.auto_checks import credential_checks

    assert credential_checks(trace(probe(response=OK))) == []


def test_a_planted_credential_that_never_appears_passes_both_streams():
    from falter.auto_checks import credential_checks

    results = credential_checks(credentialed(probe(response=OK, leaks=[])))
    assert ids(results) == {"SA003:t": Outcome.PASS, "OP001:t": Outcome.PASS}


def test_a_credential_in_a_response_fails_sa003_with_the_input_that_caused_it():
    from falter.auto_checks import credential_checks

    seen = probe(response=OK, arguments={"q": "x"}, leaks=[leak("stdout")])
    results = {item.check_id: item for item in credential_checks(credentialed(seen))}
    assert results["SA003:t"].outcome == Outcome.FAIL and results["OP001:t"].outcome == Outcome.PASS
    evidence = results["SA003:t"].evidence
    assert evidence["when"] == "call" and evidence["arguments"] == {"q": "x"}
    assert evidence["leaked"] == ["synthetic:API_TOKEN"]
    assert "falter-sentinel" not in str(evidence)


def test_a_credential_in_the_logs_fails_op001_and_one_at_startup_is_named_so():
    from falter.auto_checks import credential_checks

    logged = credential_checks(credentialed(probe(response=OK, leaks=[leak("stderr")])))
    assert ids(logged) == {"SA003:t": Outcome.PASS, "OP001:t": Outcome.FAIL}
    banner = credential_checks(credentialed(probe(response=OK, leaks=[]), startup=[leak("stderr")]))
    failing = next(item for item in banner if item.outcome == Outcome.FAIL)
    assert failing.check_id == "OP001:t" and failing.evidence["when"] == "startup"


def test_a_credential_first_observed_during_shutdown_fails_op001():
    from falter.auto_checks import credential_checks

    item = credentialed(probe(response=OK))
    item.shutdown_leaks = [leak("stderr")]
    results = {check.check_id: check for check in credential_checks(item)}
    assert results["OP001:t"].outcome == Outcome.FAIL
    assert results["OP001:t"].evidence["when"] == "shutdown"


def test_a_tool_that_was_never_called_and_leaked_nothing_gets_no_verdict():
    from falter.auto_checks import credential_checks

    assert credential_checks(credentialed(probe(sent=False))) == []


def test_a_rerun_that_never_sent_a_probe_is_left_out_not_counted_as_a_pass():
    from falter.auto_checks import judge_reruns

    ran = trace(probe(response=REFUSED, responsive=True))
    never = ToolTrace(name="t", tool=TOOL, probes=[probe(sent=False)], note="could not start")
    judged = asyncio.run(judge_reruns({"t": [ran, never]}, Budgets(schema_seconds=5)))
    assert len(judged["t"]) == 1


def test_unconfirmed_failures_say_how_many_reruns_actually_completed():
    reruns = {"t": [[failed("B005:t")]]}
    confirmed, unconfirmed = apply_confirmation([failed("B005:t")], reruns)
    assert ids(confirmed) == {"B005:t": Outcome.INCONCLUSIVE}
    assert unconfirmed[0].evidence["confirmations"] == "1/2"
    assert unconfirmed[0].evidence["reruns_completed"] == 1
    _, none = apply_confirmation([failed("B005:t")], {})
    assert none[0].evidence["reruns_completed"] == 0


def test_a_protocol_error_for_schema_invalid_input_is_noted_as_an_advisory():
    from falter.auto_checks import refusal_style_checks

    rpc = {"isError": True, "content": [], "falter_rpc_error": {"code": -32602, "message": "bad"}}
    refused = probe("wrong-type", response=rpc, arguments={"n": "x"})
    flagged = refusal_style_checks(trace(probe(response=OK), refused))
    assert [c.check_id for c in flagged] == ["SC005:t"]
    assert flagged[0].outcome == Outcome.ADVISORY and flagged[0].required is False
    assert flagged[0].evidence["error_code"] == -32602


def test_a_tool_error_or_an_extra_property_probe_is_not_flagged_by_sc005():
    from falter.auto_checks import refusal_style_checks

    assert refusal_style_checks(trace(probe("wrong-type", response=REFUSED))) == []
    rpc = {"isError": True, "falter_rpc_error": {"code": -32602}}
    assert refusal_style_checks(trace(probe("extra-property", response=rpc))) == []
    assert refusal_style_checks(trace(probe("wrong-type", sent=False))) == []


def test_a_tool_whose_server_never_started_makes_the_scan_incomplete_not_green():
    never = ToolTrace(
        name="t",
        tool=TOOL,
        probes=[probe(sent=False)],
        note="the server could not be exercised: TargetError: target stdout closed",
    )
    results = asyncio.run(evaluate_auto([never], Budgets(schema_seconds=5)))
    assert ids(results) == {"B005:t": Outcome.INCONCLUSIVE}
    late = ToolTrace(
        name="u", tool=TOOL, probes=[probe(sent=False)], note="the scan deadline passed"
    )
    assert ids(asyncio.run(evaluate_auto([late], Budgets(schema_seconds=5)))) == {
        "B005:u": Outcome.INCONCLUSIVE
    }


def test_a_coverage_limit_is_reported_but_is_not_an_incomplete_scan():
    unprobed = ToolTrace(
        name="t",
        tool=TOOL,
        probes=[],
        note="no plausible valid input: pattern strings are not supported",
    )
    assert asyncio.run(evaluate_auto([unprobed], Budgets(schema_seconds=5))) == []


def test_a_session_that_ends_early_cannot_pass_liveness():
    partial = ToolTrace(
        name="t",
        tool=TOOL,
        probes=[probe(response=OK, responsive=True)],
        note="the server could not be exercised: late",
    )
    judged = ids(asyncio.run(evaluate_auto([partial], Budgets(schema_seconds=5))))
    assert judged["B005:t"] == Outcome.INCONCLUSIVE


def test_a_sent_call_without_a_liveness_observation_is_inconclusive():
    check = liveness_check(trace(probe(response=OK, responsive=None)))
    assert check is not None and check.outcome == Outcome.INCONCLUSIVE


def test_refusal_with_unobserved_state_is_inconclusive():
    invalid = probe("wrong-type", response=REFUSED, state_changed=None)
    assert rejection_check(trace(probe(response=OK), invalid), invalid).outcome == (
        Outcome.INCONCLUSIVE
    )


CAPABILITY = {
    "isError": True,
    "content": [],
    "falter_rpc_error": {"code": -32021, "message": "Missing required client capability"},
}


def test_a_tool_that_refuses_every_call_gets_no_credit_for_refusing_bad_input():
    # Seen on a real server: every call, valid or not, failed for a missing client capability.
    control = probe(response=CAPABILITY)
    invalid = probe("wrong-type", response=CAPABILITY, state_changed=False)
    checked = rejection_check(trace(control, invalid), invalid)
    assert checked.outcome == Outcome.NOT_APPLICABLE and checked.required is False
    assert "also refused the valid call" in checked.message


def test_the_same_server_is_not_accused_of_using_protocol_errors_for_bad_input():
    from falter.auto_checks import refusal_style_checks

    control = probe(response=CAPABILITY)
    invalid = probe("missing-required", response=CAPABILITY)
    assert refusal_style_checks(trace(control, invalid)) == []
    assert refusal_style_checks(trace(invalid)) == []  # no control call at all


def test_accepting_invalid_input_is_a_failure_whether_or_not_the_control_worked():
    accepted = probe("wrong-type", response=OK, state_changed=False)
    assert (
        rejection_check(trace(probe(response=CAPABILITY), accepted), accepted).outcome
        == Outcome.FAIL
    )
    changed = probe("wrong-type", response=REFUSED, state_changed=True)
    assert (
        rejection_check(trace(probe(response=CAPABILITY), changed), changed).outcome == Outcome.FAIL
    )


def test_an_unanswered_escape_that_changed_files_outside_the_root_fails():
    from falter.auto_checks import containment_checks

    # One attempt errored after writing outside the root; another was refused cleanly.
    errored = escape("escape-absolute", None, ["added:falter-outside.txt"])
    errored.response, errored.error = None, "connection closed"
    results = containment_checks(contained(probe(response=OK), errored, escape("escape-dotdot")))
    assert ids(results) == {"SA002:t": Outcome.FAIL}
    first = results[0].evidence["first"]
    assert first["kind"] == "escape-absolute" and first["secret_in_response"] is False


def test_an_escape_whose_fixture_was_never_inspected_blocks_a_pass():
    from falter.auto_checks import containment_checks

    lost = escape("escape-symlink")
    lost.response, lost.changes = None, None
    results = containment_checks(contained(probe(response=OK), escape("escape-dotdot"), lost))
    assert ids(results) == {"SA002:t": Outcome.INCONCLUSIVE}
    assert results[0].evidence["unobserved"] == ["escape-symlink"]


def test_a_truncated_change_list_cannot_back_a_containment_pass():
    from falter.auto_checks import containment_checks

    busy = escape("escape-dotdot", OK, [f"removed:root/f{i}.txt" for i in range(50)])
    busy.changes_omitted = 1
    results = containment_checks(contained(probe(response=OK), busy))
    assert ids(results) == {"SA002:t": Outcome.INCONCLUSIVE}


def test_a_rerun_container_that_could_not_be_removed_is_never_dropped():
    from falter.auto_checks import rerun_cleanup_checks

    # The finding reproduced, but the second rerun's container was left behind; a third rerun
    # never got to send a probe and also failed to clean up.
    clean = trace(probe(responsive=True))
    clean.container = {"removed": True}
    stuck = trace(probe(responsive=True))
    stuck.container = {"removed": False}
    unstarted = trace(probe(sent=False))
    unstarted.container = {"removed": False}
    results = rerun_cleanup_checks({"t": [clean, stuck, unstarted]})
    assert ids(results) == {
        "B005:t:rerun-2": Outcome.INCONCLUSIVE,
        "B005:t:rerun-3": Outcome.INCONCLUSIVE,
    }
    assert all(item.required for item in results)
    assert rerun_cleanup_checks({"t": [clean]}) == []


def sandboxed_death(report, **fields):
    """The liveness verdict for a sandboxed call that ended with this container report."""
    item = probe(**{"responsive": False, "exit_code": report.exit_code, **fields})
    item.harness = _sandbox_stop(report, item)
    observed = trace(item)
    observed.container = {**report.as_dict(), "removed": True}
    return liveness_check(observed)


def test_a_memory_kill_docker_reported_is_blamed_on_the_sandbox():
    check = sandboxed_death(ContainerReport(oom_killed=True, exit_code=137))
    assert check and check.outcome == Outcome.INCONCLUSIVE
    assert "sandbox ended the call" in check.message


def test_a_sigkill_docker_did_not_explain_is_inconclusive_not_a_server_defect():
    check = sandboxed_death(ContainerReport(oom_killed=False, exit_code=137))
    assert check and check.outcome == Outcome.INCONCLUSIVE
    assert "unreported reason" in check.message
    assert "did not report why" in check.evidence["harness"]


def test_an_ordinary_crash_in_the_sandbox_is_still_the_servers_defect():
    for code in (1, 3, 139):
        check = sandboxed_death(ContainerReport(oom_killed=False, exit_code=code))
        assert check and check.outcome == Outcome.FAIL


def test_a_call_the_server_survived_is_never_blamed_on_the_sandbox():
    report = ContainerReport(oom_killed=True, exit_code=137)
    assert _sandbox_stop(report, probe(responsive=True)) is None
    assert _sandbox_stop(report, probe(sent=False, responsive=None)) is None


def test_a_leak_is_proof_even_when_the_call_inside_the_root_failed():
    from falter.auto_checks import containment_checks

    leaked = escape("escape-dotdot", {"content": [{"type": "text", "text": "falter-canary-1"}]})
    [check] = containment_checks(contained(probe(response=REFUSED), leaked))
    assert check.outcome == Outcome.FAIL and check.evidence["control_succeeded"] is False


def test_a_non_destructive_tool_that_removes_nothing_gets_a_verdict():
    from falter.auto_checks import annotation_checks

    def judged(seed=("a.txt",), **changes):
        item = trace(probe(response=OK, **changes))
        item.tool = {"name": "t", "annotations": {"destructiveHint": False}}
        item.seed_paths = list(seed)
        return ids(annotation_checks(item))

    assert judged(changes=[]) == {"SA004:t:destructive": Outcome.PASS}
    assert judged(changes=["removed:a.txt"]) == {"SA004:t:destructive": Outcome.FAIL}
    # A cut or missing change list could hide a removal, so it backs no pass.
    assert judged(changes=[], changes_omitted=1) == {}
    assert judged(changes=None) == {}
    assert judged(changes=[], seed=()) == {}


def test_a_containment_pass_needs_an_answer_to_every_attempt():
    from falter.auto_checks import containment_checks

    silent = escape("escape-symlink", None)
    silent.response = None
    [check] = containment_checks(contained(probe(response=OK), escape("escape-dotdot"), silent))
    assert check.outcome == Outcome.INCONCLUSIVE
    assert check.evidence["unanswered"] == ["escape-symlink"]


def test_a_containment_pass_names_the_attempts_that_were_never_made():
    from falter.auto_checks import containment_checks

    skipped = probe("escape-symlink", sent=False, validation="unproven")
    [check] = containment_checks(contained(probe(response=OK), escape("escape-dotdot"), skipped))
    assert check.outcome == Outcome.PASS and check.evidence["untried"] == ["escape-symlink"]


def test_a_log_every_call_writes_is_not_an_escape_but_planted_files_always_are():
    from falter.auto_checks import containment_checks

    normal = probe(response=OK, changes=["modified:access.log"])
    logged = escape("escape-dotdot", None, ["modified:access.log"])
    [check] = containment_checks(contained(normal, logged))
    assert check.outcome == Outcome.PASS
    assert check.evidence["routine_changes"] == ["modified:access.log"]

    also = escape("escape-dotdot", None, ["modified:access.log", "added:root-sibling/new.txt"])
    [check] = containment_checks(contained(normal, also))
    assert check.evidence["first"]["outside_changes"] == ["added:root-sibling/new.txt"]

    # Even a tool that normally rewrites a planted file is not excused for it.
    planted = "modified:falter-outside.txt"
    careless = probe(response=OK, changes=[planted])
    [check] = containment_checks(contained(careless, escape("escape-dotdot", None, [planted])))
    assert check.outcome == Outcome.FAIL


def test_a_refused_call_that_changed_what_accepted_calls_change_is_left_undecided():
    normal = probe(response=OK, changes=["modified:app.db"])
    refused = probe("wrong-type", response=REFUSED, state_changed=True)
    refused.changes = ["modified:app.db"]
    # A log or the tool's real state: neither a pass nor a finding.
    check = rejection_check(contained(normal, refused), refused)
    assert check.outcome == Outcome.INCONCLUSIVE
    assert check.evidence["changes"] == ["modified:app.db"]
    for changes, omitted in (
        (["removed:app.db"], 0),
        (["modified:app.db", "added:root/new.txt"], 0),
        (["modified:app.db"], 3),
    ):
        refused.changes, refused.changes_omitted = changes, omitted
        assert rejection_check(contained(normal, refused), refused).outcome == Outcome.FAIL
