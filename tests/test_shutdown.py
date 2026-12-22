"""OP003: does a stdio server exit by itself once its input closes?"""

from falter.auto_checks import ToolTrace, apply_confirmation, shutdown_check
from falter.models import Outcome


def trace(name: str, exited: bool | None) -> ToolTrace:
    state = None if exited is None else {"exited_on_stdin_close": exited, "grace_seconds": 2.0}
    return ToolTrace(name=name, tool={"name": name}, shutdown=state)


def test_a_server_that_exits_in_every_session_passes():
    result = shutdown_check([trace("a", True), trace("b", True)])
    assert result and result.outcome == Outcome.PASS and result.check_id == "OP003"
    assert result.evidence["sessions_observed"] == 2


def test_a_server_that_never_exits_fails_and_is_blamed_on_the_first_tool():
    result = shutdown_check([trace("first", False), trace("second", False)])
    assert result and result.outcome == Outcome.FAIL and result.check_id == "OP003:first"
    assert result.evidence["tool"] == "first" and result.evidence["sessions_still_running"] == 2


def test_a_mix_of_outcomes_is_only_an_advisory_and_never_gates():
    result = shutdown_check([trace("a", True), trace("b", False)])
    assert result and result.outcome == Outcome.ADVISORY and result.required is False


def test_sessions_that_did_not_end_cleanly_are_not_judged():
    assert shutdown_check([trace("a", None), trace("b", None)]) is None
    result = shutdown_check([trace("a", None), trace("b", True)])
    assert result and result.outcome == Outcome.PASS and result.evidence["sessions_observed"] == 1


def test_a_failure_needs_the_reruns_to_agree():
    failing = shutdown_check([trace("a", False)])
    assert failing
    kept, unconfirmed = apply_confirmation([failing], {"a": [[failing], []]})
    [incomplete] = kept
    assert incomplete.check_id == failing.check_id
    assert incomplete.outcome == Outcome.INCONCLUSIVE and incomplete.required
    assert unconfirmed == [failing]
    kept, unconfirmed = apply_confirmation([failing], {"a": [[failing], [failing]]})
    assert kept == [failing] and unconfirmed == []


def test_a_rerun_that_exits_properly_settles_the_failure_as_not_reproduced():
    failing, passing = shutdown_check([trace("a", False)]), shutdown_check([trace("a", True)])
    assert failing and passing
    kept, unconfirmed = apply_confirmation([failing], {"a": [[passing], [passing]]})
    assert kept == [] and unconfirmed == [failing]


def test_repro_can_see_that_a_shutdown_failure_was_fixed():
    from falter.auto_checks import matching_check

    passing = shutdown_check([trace("a", True)])
    assert passing and matching_check([passing], "OP003:a") is passing
    assert matching_check([passing], "SA004:a") is None
