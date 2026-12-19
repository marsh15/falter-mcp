import json

import pytest
from typer.testing import CliRunner

from falter.cli import app
from falter.reference_benchmark import (
    CASES,
    CLEAN,
    Case,
    RunOutcome,
    benchmark_reference,
    judge,
    render_markdown,
    summarize,
    wilson,
)

ENV = {
    "falter": "0.1.0",
    "mcp": "2.3.0",
    "python": "3.12",
    "platform": "test",
    "machine": "x",
    "cpus": 1,
    "started": "now",
}


def test_wilson_interval_matches_known_values():
    low, high = wilson(10, 10)
    assert round(low, 3) == 0.722 and high == 1.0
    low, high = wilson(0, 10)
    assert low == 0.0 and round(high, 3) == 0.278
    low, high = wilson(5, 10)
    assert round(low, 3) == 0.237 and round(high, 3) == 0.763
    assert wilson(0, 0) == (0.0, 1.0)


def test_more_runs_narrow_the_interval():
    narrow = wilson(50, 50)
    wide = wilson(5, 5)
    assert (1 - narrow[0]) < (1 - wide[0])


def test_every_bug_the_server_offers_has_a_case_in_the_tier_that_finds_it():
    import importlib.util
    from pathlib import Path

    spec = importlib.util.spec_from_file_location(
        "reference_server", Path(__file__).resolve().parents[1] / "reference/server.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    covered = {case.bug for case in CASES}
    assert covered == set(module.BUGS) | set(module.AUTO_BUGS)
    assert len({case.id for case in CASES}) == len(CASES)
    assert {case.tier for case in CLEAN} == {"profile", "auto"}


def result(failed=(), unconfirmed=(), exit_code=None, other_outcomes=()):
    checks = [{"check_id": name, "outcome": "fail"} for name in failed]
    checks += [{"check_id": f"X{i}", "outcome": o} for i, o in enumerate(other_outcomes)]
    checks.append({"check_id": "OK", "outcome": "pass"})
    code = (1 if failed else 0) if exit_code is None else exit_code
    return {
        "checks": checks,
        "unconfirmed": [{"check_id": name} for name in unconfirmed],
        "exit_code": code,
    }


def test_a_bug_counts_as_detected_only_when_its_expected_checks_failed_and_the_gate_failed():
    case = Case("b", "auto", frozenset({"A:t", "B:t"}))
    assert judge(case, result(["A:t", "B:t", "C:t"])).detected
    assert not judge(case, result(["A:t"])).detected
    assert not judge(case, result(["A:t", "B:t"], exit_code=0)).detected


def test_the_clean_control_must_have_no_failure_no_unconfirmed_and_nothing_incomplete():
    clean = Case(None, "auto")
    assert judge(clean, result()).clean
    assert not judge(clean, result(["A:t"])).clean
    assert not judge(clean, result(unconfirmed=["A:t"])).clean
    assert not judge(clean, result(other_outcomes=["inconclusive"])).clean


def test_a_flaky_bug_is_handled_only_if_it_stays_off_the_gate_and_in_the_unconfirmed_list():
    flaky = Case("f", "auto", frozenset({"B005:t"}), flaky=True)
    assert judge(flaky, result(unconfirmed=["B005:t"])).detected
    assert not judge(flaky, result(["B005:t"])).detected  # it became a finding: not handled
    assert not judge(flaky, result()).detected  # it was lost entirely


def test_an_advisory_bug_is_detected_only_when_the_advisory_appears_and_the_gate_stays_green():
    case = Case("a", "auto", frozenset({"SA006:descriptions"}), advisory=True)
    noted = result(other_outcomes=["advisory"])
    noted["checks"][0]["check_id"] = "SA006:descriptions"
    assert judge(case, noted).detected
    assert not judge(case, result()).detected  # nothing was noted
    failing = result(["SA006:descriptions"])
    assert not judge(case, failing).detected  # it should never fail the run
    assert not judge(Case(None, "auto"), noted).clean  # and a clean server may not note anything


def outcomes(case, *flags):
    return [RunOutcome(detected=f, clean=f) for f in flags]


def test_the_summary_reports_runs_successes_intervals_and_other_failures():
    bug = CASES[0]
    runs = {
        CLEAN[0].id: outcomes(CLEAN[0], True, True),
        bug.id: [
            RunOutcome(detected=True, failed=sorted(bug.expected | {"Z:extra"})),
            RunOutcome(detected=False),
        ],
    }
    summary = summarize(runs, 2, ENV)
    assert summary["controls"] == {"runs": 2, "clean": 2, "wilson_95": [0.3424, 1.0]}
    assert summary["detection"]["detected"] == 1 and summary["detection"]["runs"] == 2
    case = next(c for c in summary["cases"] if c["id"] == bug.id)
    assert case["other_failures"] == ["Z:extra"] and case["successes"] == 1
    assert summary["exit_code"] == 1


def test_only_the_cases_that_ran_are_summarized_and_incomplete_runs_are_not_a_pass():
    only = {CLEAN[1].id: outcomes(CLEAN[1], True)}
    summary = summarize(only, 1, ENV)
    assert [c["id"] for c in summary["cases"]] == [CLEAN[1].id]
    assert summary["detection"]["bug_cases"] == 0 and summary["exit_code"] == 0
    short = summarize({CLEAN[1].id: outcomes(CLEAN[1], True)}, 2, ENV)
    assert short["exit_code"] == 2
    errored = {CLEAN[1].id: [RunOutcome(error="Boom: x")]}
    assert summarize(errored, 1, ENV)["exit_code"] == 2


def test_the_markdown_is_generated_from_the_summary_and_makes_no_claim_about_real_servers():
    runs = {CLEAN[0].id: outcomes(CLEAN[0], True), CASES[0].id: [RunOutcome(detected=True)]}
    text = render_markdown(summarize(runs, 1, ENV))
    assert text.startswith("# Benchmarks") and "Do not edit" in text
    assert "1 of 1 runs" in text and f"`{CASES[0].id}`" in text
    assert "not a claim about real servers" in text


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"repeat": 0}, "repeat"),
        ({"parallel": 0}, "parallel"),
        ({"case_ids": ["auto/nonexistent"]}, "known case ids"),
    ],
)
def test_bad_requests_are_rejected_before_anything_runs(tmp_path, kwargs, message):
    import asyncio

    with pytest.raises(ValueError, match=message):
        asyncio.run(benchmark_reference(tmp_path / "out", **kwargs))
    assert not (tmp_path / "out").exists()


@pytest.mark.reference
def test_a_real_run_of_one_case_writes_raw_json_and_regenerable_markdown(tmp_path):
    outcome = CliRunner().invoke(
        app,
        [
            "benchmark",
            "--suite",
            "reference",
            "--output",
            str(tmp_path / "bench"),
            "--markdown",
            str(tmp_path / "BENCHMARKS.md"),
            "--case",
            "profile/clean",
            "--case",
            "profile/corrupt-file",
        ],
    )
    assert outcome.exit_code == 0, outcome.output
    raw = json.loads((tmp_path / "bench" / "summary.json").read_text())
    assert raw["detection"]["detected"] == 1 and raw["controls"]["clean"] == 1
    assert (tmp_path / "BENCHMARKS.md").read_text() == render_markdown(raw)
