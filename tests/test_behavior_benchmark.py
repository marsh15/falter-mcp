import asyncio
import json
import stat

import pytest
from typer.testing import CliRunner

from falter.behavior_benchmark import CASES, benchmark_behavior
from falter.cli import app


@pytest.mark.benchmark
def test_behavioral_defects_are_activated_and_detected_with_clean_controls(tmp_path):
    summary = asyncio.run(benchmark_behavior(tmp_path / "behavior"))
    assert summary["scope"] == "behavioral-contracts"
    assert summary["eligible"] == summary["activated"] == summary["detected"] == len(CASES)
    assert summary["blocked"] == summary["missed"] == summary["false_positive_clean"] == 0
    assert summary["exit_code"] == 0
    assert {case["expected_check"] for case in summary["cases"]} == {
        "B001",
        "B002",
        "B003",
        "SC003",
    }
    for case in summary["cases"]:
        assert case["clean_pass"]
        assert case["outcomes"] == {"clean": "pass", "mutant": "fail"}
        assert case["run_exits"] == {"clean": 0, "mutant": 1}
        assert set(case["bundles"]) == {"clean", "mutant"}
        for name in case["bundles"].values():
            assert (tmp_path / "behavior" / name / "manifest.json").exists()
    path = tmp_path / "behavior/summary.json"
    assert json.loads(path.read_text()) == summary
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.parametrize("kind", ["missed", "false-positive"])
def test_decision_errors_do_not_change_observed_activation(tmp_path, monkeypatch, kind):
    import falter.runner

    original = falter.runner.run

    async def incorrect_decision(target, profile, output):
        result = await original(target, profile, output)
        if kind == "missed" and target.command[-1] == "mutant":
            result["checks"][0]["outcome"] = "pass"
            result["exit_code"] = 0
        elif kind == "false-positive" and target.command[-1] == "clean":
            result["checks"][0]["outcome"] = "fail"
            result["exit_code"] = 1
        return result

    monkeypatch.setattr(falter.runner, "run", incorrect_decision)
    summary = asyncio.run(benchmark_behavior(tmp_path / "behavior", case_ids=("file-corruption",)))
    assert summary["activated"] == 1
    assert summary["exit_code"] == 1
    assert summary["missed"] == (1 if kind == "missed" else 0)
    assert summary["false_positive_clean"] == (1 if kind == "false-positive" else 0)


def test_unexecuted_cases_cannot_produce_a_passing_benchmark(tmp_path, monkeypatch):
    import falter.runner

    async def unavailable(*args):
        raise OSError("controlled prerequisite unavailable")

    monkeypatch.setattr(falter.runner, "run", unavailable)
    summary = asyncio.run(benchmark_behavior(tmp_path / "behavior", case_ids=("file-corruption",)))
    assert summary["blocked"] == 1
    assert summary["activated"] == summary["detected"] == 0
    assert summary["cases"][0]["bundles"] == {}
    assert summary["exit_code"] == 2


@pytest.mark.parametrize("selection", [(), ("../unsafe",), ("file-corruption", "file-corruption")])
def test_unknown_or_duplicate_cases_are_rejected_before_execution(tmp_path, selection):
    with pytest.raises(ValueError):
        asyncio.run(benchmark_behavior(tmp_path / "behavior", case_ids=selection))
    assert not (tmp_path / "behavior").exists()


def test_cli_rejects_unknown_suite_before_creating_output(tmp_path):
    result = CliRunner().invoke(
        app, ["benchmark", "--suite", "unknown", "--output", str(tmp_path / "out")]
    )
    assert result.exit_code == 2, result.output
    assert not (tmp_path / "out").exists()


def test_cli_runs_the_selected_behavior_suite(tmp_path, monkeypatch):
    import falter.behavior_benchmark

    original = benchmark_behavior

    async def selected(output):
        return await original(output, case_ids=("file-corruption",))

    monkeypatch.setattr(falter.behavior_benchmark, "benchmark_behavior", selected)
    result = CliRunner().invoke(
        app, ["benchmark", "--suite", "behavior", "--output", str(tmp_path / "out")]
    )
    assert result.exit_code == 0, result.output
    recorded = json.loads((tmp_path / "out/summary.json").read_text())
    assert recorded["scope"] == "behavioral-contracts"
    assert recorded["eligible"] == recorded["detected"] == 1


def test_combined_suite_preserves_incomplete_cases_and_evidence_paths(tmp_path, monkeypatch):
    import falter.behavior_benchmark
    import falter.benchmark

    def summary(output, name, *, blocked):
        output.mkdir(mode=0o700)
        return falter.benchmark.write_summary(
            output,
            [
                {
                    "id": name,
                    "eligible": True,
                    "activated": not blocked,
                    "detected": not blocked,
                    "missed": False,
                    "blocked": blocked,
                    "false_positive_clean": False,
                    "bundles": {"clean": name + "-clean"},
                }
            ],
            name,
        )

    async def schema(output):
        return summary(output, "schema-case", blocked=False)

    async def behavior(output):
        return summary(output, "behavior-case", blocked=True)

    monkeypatch.setattr(falter.benchmark, "_schema_benchmark", schema)
    monkeypatch.setattr(falter.behavior_benchmark, "benchmark_behavior", behavior)
    result = asyncio.run(falter.benchmark.benchmark(tmp_path / "all", suite="all"))
    assert result["exit_code"] == 2
    assert result["eligible"] == 2 and result["blocked"] == 1
    assert [case["id"] for case in result["cases"]] == [
        "schema/schema-case",
        "behavior/behavior-case",
    ]
    assert result["cases"][1]["bundles"]["clean"] == "behavior/behavior-case-clean"
