import asyncio
import json
from pathlib import Path

import pytest

from falter.historical_benchmark import (
    CASES,
    GIT,
    RECIPES,
    Case,
    RunOutcome,
    benchmark_historical,
    judge,
    render_markdown,
    success,
    summarize,
)
from falter.sandbox.recipe import Recipe

AFFECTED = Case("a.json", "1.0", "affected")
FIXED = Case("f.json", "2.0", "fixed")
ENV = {
    "falter": "0.1.0",
    "mcp": "2.3.0",
    "python": "3.12",
    "platform": "x",
    "machine": "y",
    "started": "z",
}


def result(findings=(), verdicts=("pass",), **extra):
    checks = [
        {"check_id": f"SA002:tool{i}", "outcome": outcome} for i, outcome in enumerate(verdicts)
    ]
    return {
        "findings": [{"check_id": name} for name in findings],
        "checks": checks,
        "coverage": {"tools_total": 3, "tools_probed": 3, "tools_succeeded": 2},
        "controls": {"image": "falter-x:abc"},
        **extra,
    }


def test_an_affected_version_is_detected_only_by_a_finding_of_the_matching_class():
    assert judge(AFFECTED, result(["SA002:read_file"], ["fail"])).status == "detected"
    assert judge(AFFECTED, result(["B005:read_file"], ["pass"])).status == "missed"
    assert judge(AFFECTED, result()).status == "missed"


def test_a_fixed_version_is_clean_only_when_containment_was_actually_judged():
    assert judge(FIXED, result(verdicts=["pass", "pass"])).status == "clean"
    assert judge(FIXED, result(["SA002:read_file"], ["fail", "pass"])).status == "false-positive"
    # Nothing failed, but nothing was proven either way: that is not "clean".
    assert judge(FIXED, result(verdicts=[])).status == "unverified"
    assert judge(FIXED, result(verdicts=["pass", "inconclusive"])).status == "unverified"
    assert judge(FIXED, result(verdicts=["inconclusive"])).status == "unverified"


def test_a_git_version_is_judged_by_option_injection_not_path_containment():
    affected = Case("g.json", "1.0", "affected", family=GIT)
    fixed = Case("h.json", "2.0", "fixed", family=GIT)
    injected = {
        "findings": [{"check_id": "SA007:git_diff"}],
        "checks": [
            {"check_id": "SA002:git_diff", "outcome": "pass"},
            {"check_id": "SA007:git_diff", "outcome": "fail"},
        ],
    }
    outcome = judge(affected, injected)
    assert outcome.status == "detected" and outcome.verdicts["fail"] == 1
    assert judge(affected, result(["SA002:git_diff"], ["fail"])).status == "missed"
    assert judge(fixed, injected).status == "false-positive"
    assert affected.id == "git/1.0"


def test_other_classes_of_finding_do_not_make_a_fixed_version_a_false_positive():
    other = judge(FIXED, result(["SC002:x:valid"], ["pass"]))
    assert other.status == "clean" and other.findings == ["SC002:x:valid"]


def test_success_means_detected_for_affected_and_clean_for_fixed():
    assert success(AFFECTED, RunOutcome(status="detected"))
    assert not success(AFFECTED, RunOutcome(status="clean"))
    assert success(FIXED, RunOutcome(status="clean"))
    assert not success(FIXED, RunOutcome(status="unverified"))


def outcomes(case, *statuses):
    return [
        RunOutcome(status=s, verdicts={"pass": 2, "fail": 0, "inconclusive": 0}) for s in statuses
    ]


def test_the_summary_counts_by_expectation_and_is_not_a_pass_when_anything_is_missing():
    runs = {
        CASES[0].id: outcomes(CASES[0], "detected", "detected"),
        CASES[1].id: outcomes(CASES[1], "clean", "clean"),
        CASES[2].id: outcomes(CASES[2], "clean", "clean"),
    }
    summary = summarize(runs, 2, ENV)
    assert summary["affected"] == {"runs": 2, "detected": 2}
    assert summary["fixed"] == {"runs": 4, "clean": 4} and summary["exit_code"] == 0
    runs[CASES[1].id] = outcomes(CASES[1], "clean", "unverified")
    assert summarize(runs, 2, ENV)["exit_code"] == 1
    assert summarize({CASES[0].id: outcomes(CASES[0], "detected")}, 2, ENV)["exit_code"] == 2
    errored = {CASES[0].id: [RunOutcome(error="SandboxError: docker is stopped")]}
    assert summarize(errored, 1, ENV)["exit_code"] == 2


def test_the_markdown_is_generated_from_the_data_and_states_its_limits():
    runs = {CASES[0].id: outcomes(CASES[0], "detected"), CASES[1].id: outcomes(CASES[1], "clean")}
    text = render_markdown(summarize(runs, 1, ENV))
    assert text.startswith("# Historical versions") and "Do not edit" in text
    assert "1 of 1 runs" in text and "`2025.3.28`" in text
    assert "not a measure of how it will do on other servers" in text
    assert "cymulate.com" in text and "GHSA-9xwc-hfwc-8w59" not in text
    runs[CASES[3].id] = outcomes(CASES[3], "detected")
    text = render_markdown(summarize(runs, 1, ENV))
    assert "GHSA-9xwc-hfwc-8w59" in text and "| git | `2025.11.25` | affected |" in text
    assert "2 of 2 runs" in text and "2 server families" in text


def test_every_case_points_at_a_valid_pinned_recipe():
    for case in CASES:
        recipe = Recipe.model_validate_json((RECIPES / case.recipe).read_text())
        assert recipe.source.version == case.version
        assert recipe.fs_root == "/work/root"
    assert [c.expectation for c in CASES] == ["affected", "fixed", "fixed", "affected", "fixed"]
    assert [c.family.name for c in CASES] == ["filesystem"] * 3 + ["git"] * 2


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [({"repeat": 0}, "repeat"), ({"case_ids": ["filesystem/9.9.9"]}, "known case ids")],
)
def test_bad_requests_are_rejected_before_anything_is_built(tmp_path, kwargs, message):
    with pytest.raises(ValueError, match=message):
        asyncio.run(benchmark_historical(tmp_path / "out", **kwargs))
    assert not (tmp_path / "out").exists()


def test_raw_data_is_not_overwritten(tmp_path: Path):
    (tmp_path / "out").mkdir()
    with pytest.raises(ValueError, match="already exists"):
        asyncio.run(benchmark_historical(tmp_path / "out"))
    assert json.dumps(ENV)


ROOT = Path(__file__).resolve().parents[1]


def test_the_committed_reports_are_exactly_what_their_raw_data_generates():
    from falter.reference_benchmark import render_markdown as render_reference

    pairs = [
        (
            ROOT / "docs/benchmarks/historical-summary.json",
            ROOT / "docs/benchmarks/historical.md",
            render_markdown,
        ),
        (ROOT / "docs/benchmarks/reference-summary.json", ROOT / "BENCHMARKS.md", render_reference),
    ]
    for raw, report, render in pairs:
        assert report.read_text() == render(json.loads(raw.read_text())), (
            f"{report.name} was edited by hand or is stale; regenerate it from {raw.name}"
        )
