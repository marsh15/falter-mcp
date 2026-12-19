import pytest

from falter.models import CheckResult, Outcome
from falter.policy import exit_code


def result(outcome, required=True):
    return CheckResult(check_id="check", outcome=outcome, required=required, message="")


@pytest.mark.parametrize(
    "outcome",
    [
        Outcome.ADVISORY,
        Outcome.NOT_APPLICABLE,
        Outcome.UNSUPPORTED,
        Outcome.BLOCKED,
        Outcome.INCONCLUSIVE,
    ],
)
def test_required_incomplete_takes_precedence_over_failure(outcome):
    assert exit_code([result(Outcome.FAIL), result(outcome)]) == 2


def test_harness_errors_always_take_precedence():
    assert exit_code([result(Outcome.FAIL), result(Outcome.HARNESS_ERROR, False)]) == 2


def test_required_failure_fails():
    assert exit_code([result(Outcome.PASS), result(Outcome.FAIL)]) == 1


def test_optional_results_do_not_block():
    assert (
        exit_code(
            [result(Outcome.PASS), result(Outcome.FAIL, False), result(Outcome.ADVISORY, False)]
        )
        == 0
    )
    assert exit_code([]) == 0
