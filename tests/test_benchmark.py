import asyncio
import json
import stat
from pathlib import Path

import pytest

from falter.benchmark import CASES, benchmark


@pytest.mark.benchmark
def test_injected_benchmark_runs_all_paired_cases(tmp_path: Path):
    output = tmp_path / "benchmark"
    summary = asyncio.run(benchmark(output))
    assert len(CASES) >= 30
    assert len({case[0] for case in CASES}) == len(CASES)
    assert summary["scope"] == "structured-output-contracts"
    assert summary["eligible"] == len(CASES)
    assert summary["activated"] == len(CASES)
    assert summary["detected"] == len(CASES)
    assert summary["missed"] == summary["blocked"] == summary["false_positive_clean"] == 0
    assert summary["exit_code"] == 0
    assert json.loads((output / "summary.json").read_text()) == summary
    assert stat.S_IMODE(output.stat().st_mode) == 0o700
    assert stat.S_IMODE((output / "summary.json").stat().st_mode) == 0o600
