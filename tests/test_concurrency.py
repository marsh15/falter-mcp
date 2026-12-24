"""B007: identical calls made at once give the same answer as one call on its own."""

from falter.auto_checks import (
    CONCURRENT_KIND,
    REPEAT_KIND,
    SERIAL_KIND,
    ProbeRecord,
    ToolTrace,
    apply_confirmation,
    concurrency_checks,
)
from falter.models import Outcome


def reply(text="ok", error=False):
    return {"content": [{"type": "text", "text": text}], "isError": error}


def probe(kind, response=None, outcomes=None):
    record = ProbeRecord(kind, "reason", {"x": 1}, "established", sent=True, response=response)
    record.outcomes = outcomes
    return record


def trace(valid, again, together):
    outcomes = None if together is None else [{"response": r, "error": None} for r in together]
    return ToolTrace(
        name="t",
        tool={"name": "t"},
        probes=[
            probe("valid", valid),
            probe(REPEAT_KIND, again),
            probe(CONCURRENT_KIND, together[0] if together else None, outcomes),
        ],
    )


def only(checks):
    assert len(checks) == 1
    return checks[0]


def test_simultaneous_calls_that_match_the_serial_answer_pass():
    check = only(concurrency_checks(trace(reply(), reply(), [reply()] * 4)))
    assert check.outcome == Outcome.PASS and check.check_id == "B007:t"


def test_one_different_answer_fails_and_names_it():
    together = [reply(), reply("busy"), reply(), reply()]
    check = only(concurrency_checks(trace(reply(), reply(), together)))
    assert check.outcome == Outcome.FAIL
    assert [item["index"] for item in check.evidence["observed"]] == [1]


def test_a_refusal_among_simultaneous_calls_fails():
    together = [reply(), reply("no", error=True), reply(), reply()]
    check = only(concurrency_checks(trace(reply(), reply(), together)))
    assert check.outcome == Outcome.FAIL and check.evidence["observed"][0]["is_error"] is True


def test_a_tool_whose_serial_answers_differ_is_left_alone():
    # It may count or timestamp legitimately, so nothing can be said about overlapping calls.
    assert concurrency_checks(trace(reply("1"), reply("2"), [reply("3")] * 4)) == []


def test_a_serial_refusal_or_a_missing_reply_is_not_judged():
    assert concurrency_checks(trace(reply("no", error=True), reply(), [reply()] * 4)) == []
    assert concurrency_checks(trace(reply(), None, [reply()] * 4)) == []
    assert concurrency_checks(trace(reply(), reply(), [reply(), None, reply(), reply()])) == []
    assert concurrency_checks(trace(reply(), reply(), None)) == []


def test_metadata_that_differs_between_calls_is_not_a_difference():
    one = {**reply(), "_meta": {"request": 1}}
    two = {**reply(), "_meta": {"request": 2}}
    assert only(concurrency_checks(trace(one, one, [one, two, one, two]))).outcome == Outcome.PASS


def test_a_failure_needs_both_reruns_to_agree():
    bad = only(concurrency_checks(trace(reply(), reply(), [reply("busy")] * 4)))
    kept, unconfirmed = apply_confirmation([bad], {"t": [[bad], []]})
    [incomplete] = kept
    assert incomplete.check_id == bad.check_id
    assert incomplete.outcome == Outcome.INCONCLUSIVE and incomplete.required
    assert unconfirmed == [bad]
    kept, unconfirmed = apply_confirmation([bad], {"t": [[bad], [bad]]})
    assert kept == [bad] and unconfirmed == []


def test_the_answer_right_before_the_simultaneous_calls_must_still_be_the_same():
    moved = trace(reply("a"), reply("a"), [reply("a, b")] * 4)
    moved.probes.insert(2, probe(SERIAL_KIND, reply("a, b")))
    assert concurrency_checks(moved) == []
    steady = trace(reply("a"), reply("a"), [reply("a"), reply("b")])
    steady.probes.insert(2, probe(SERIAL_KIND, reply("a")))
    assert only(concurrency_checks(steady)).outcome == Outcome.FAIL
    unanswered = trace(reply("a"), reply("a"), [reply("b")] * 4)
    unanswered.probes.insert(2, probe(SERIAL_KIND, None))
    assert concurrency_checks(unanswered) == []
