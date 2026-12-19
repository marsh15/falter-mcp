"""Translate run results into a process exit status."""

from collections.abc import Iterable

from falter.models import CheckResult, Outcome


def exit_code(results: Iterable[CheckResult]) -> int:
    """Return 2 for an incomplete run, 1 for a failed run, or 0 for success."""
    results = list(results)
    if any(result.outcome == Outcome.HARNESS_ERROR for result in results):
        return 2
    if any(
        result.required and result.outcome not in {Outcome.PASS, Outcome.FAIL} for result in results
    ):
        return 2
    if any(result.required and result.outcome == Outcome.FAIL for result in results):
        return 1
    return 0
