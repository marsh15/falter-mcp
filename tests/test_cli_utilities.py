import json
import stat
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from falter import __version__
from falter.cli import app

ROOT = Path(__file__).resolve().parents[1]


def test_version_schema_export_and_refusal_to_overwrite(tmp_path: Path):
    runner = CliRunner()
    version = runner.invoke(app, ["--version"])
    assert version.exit_code == 0
    assert version.output.strip() == __version__
    destination = tmp_path / "schemas"
    assert runner.invoke(app, ["schemas", "--output", str(destination)]).exit_code == 0
    assert len(list(destination.glob("*.schema.json"))) == 5
    assert all(stat.S_IMODE(path.stat().st_mode) == 0o600 for path in destination.iterdir())
    assert runner.invoke(app, ["schemas", "--output", str(destination)]).exit_code == 2


def test_generate_concrete_cases_without_target_execution(tmp_path: Path):
    source = tmp_path / "schema.json"
    source.write_text(
        json.dumps(
            {
                "type": "object",
                "properties": {"flag": {"type": "boolean"}},
                "required": ["flag"],
                "additionalProperties": False,
            }
        )
    )
    destination = tmp_path / "cases.json"
    invocation = CliRunner().invoke(
        app,
        [
            "generate",
            str(source),
            "--output",
            str(destination),
            "--valid-count",
            "2",
            "--invalid-count",
            "2",
        ],
    )
    assert invocation.exit_code == 0, invocation.output
    cases = json.loads(destination.read_text())
    assert not cases["incomplete"]
    assert len(cases["valid"]) == len(cases["invalid"]) == 2
    assert stat.S_IMODE(destination.stat().st_mode) == 0o600


def test_reviewed_corpus_cli_runs_a_real_controlled_target(tmp_path: Path):
    target = {
        "schema_version": "1",
        "id": "fixed",
        "maintainer_owned": True,
        "command": [sys.executable, str(ROOT / "examples/file_writer.py"), "fixed"],
        "identity": "falter-demo-v2",
        "protocol_revision": "2025-11-25",
        "transport": "stdio",
        "execution": "native",
        "budgets": {"schema_seconds": 5},
    }
    (tmp_path / "target.json").write_text(json.dumps(target))
    (tmp_path / "profile.json").write_text((ROOT / "examples/profile.json").read_text())
    manifest = tmp_path / "corpus.json"
    manifest.write_text(
        json.dumps(
            {
                "schema_version": "1",
                "id": "local",
                "reviewed": True,
                "entries": [
                    {
                        "id": "fixed",
                        "target": "target.json",
                        "profile": "profile.json",
                        "exercise": True,
                    }
                ],
            }
        )
    )
    runner = CliRunner()
    assert runner.invoke(app, ["validate", str(manifest), "--kind", "corpus"]).exit_code == 0
    destination = tmp_path / "runs"
    invocation = runner.invoke(app, ["corpus", str(manifest), "--output", str(destination)])
    assert invocation.exit_code == 0, invocation.output
    summary = json.loads((destination / "corpus-result.json").read_text())
    assert summary["entries"][0]["exit_code"] == 0
    assert (destination / summary["entries"][0]["artifact"] / "result.json").is_file()


@pytest.mark.parametrize("code", [0, 1, 2])
def test_benchmark_cli_preserves_gate_status(tmp_path: Path, monkeypatch, code: int):
    calls = []

    async def benchmark(output, suite):
        calls.append(output)
        return {"exit_code": code}

    monkeypatch.setattr("falter.benchmark.benchmark", benchmark)
    destination = tmp_path / "benchmark"
    invocation = CliRunner().invoke(app, ["benchmark", "--output", str(destination)])
    assert invocation.exit_code == code
    assert calls == [destination]


@pytest.mark.parametrize("with_finding", [False, True])
def test_auto_summary_shows_incomplete_checks_alongside_coverage(
    tmp_path, monkeypatch, with_finding
):
    async def run_auto(*args, **kwargs):
        return {
            "target_identity": "reference",
            "scope": "auto_execution",
            "coverage": {"tools_probed": 3, "tools_total": 4, "tools_succeeded": 2},
            "checks": [{"check_id": "B005:t", "outcome": "inconclusive"}],
            "unconfirmed": [],
            "findings": (
                [{"check_id": "SA002:t", "reproduction": "falter repro <bundle> 12345678"}]
                if with_finding
                else []
            ),
            "exit_code": 2,
        }

    monkeypatch.setattr("falter.auto.run_auto", run_auto)
    target = tmp_path / "target.json"
    target.write_text(
        json.dumps(
            {
                "schema_version": "1",
                "id": "reference",
                "maintainer_owned": True,
                "command": [sys.executable, str(ROOT / "reference/server.py")],
                "identity": "reference",
                "protocol_revision": "auto",
                "transport": "stdio",
                "execution": "native",
            }
        )
    )
    invocation = CliRunner().invoke(app, ["auto", str(target), "--allow-native-auto"])
    assert invocation.exit_code == 2, invocation.output
    assert "tools probed 3/4, succeeded 2; incomplete 1" in invocation.output
    assert ("Finding SA002:t" in invocation.output) == with_finding
