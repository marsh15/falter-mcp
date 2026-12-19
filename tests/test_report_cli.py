import json
import stat
from pathlib import Path

from typer.testing import CliRunner

import falter.cli as cli


def test_report_cli_is_private_escaped_and_does_not_run_target(tmp_path: Path, monkeypatch):
    attack = '<script>alert(1)</script><a href="https://example.test">link</a>'
    data = {
        "schema_version": "1",
        "run_id": attack,
        "target_identity": attack,
        "scope": "inspection",
        "exit_code": 0,
        "platform": {"system": attack},
        "controls": {},
        "findings": [attack],
        "evidence": [],
        "checks": [
            {
                "check_id": "P001",
                "outcome": "pass",
                "required": True,
                "message": attack,
                "evidence": {"observed": attack},
            }
        ],
    }
    (tmp_path / "result.json").write_text(json.dumps(data))

    def no_execution(*args, **kwargs):
        raise AssertionError("report must not execute a target")

    monkeypatch.setattr("falter.runner.run", no_execution)
    runner = CliRunner()
    result = runner.invoke(cli.app, ["report", str(tmp_path)])
    assert result.exit_code == 0, result.output
    output = tmp_path / "report.html"
    html = output.read_text()
    assert "&lt;script&gt;" in html
    assert "<script>" not in html and "<a href=" not in html
    assert "Content-Security-Policy" in html
    assert "Findings" in html
    assert stat.S_IMODE(output.stat().st_mode) == 0o600
    second = runner.invoke(cli.app, ["report", str(tmp_path)])
    assert second.exit_code == 2
    assert output.read_text() == html


def test_report_cli_rejects_invalid_and_missing_run(tmp_path: Path):
    (tmp_path / "result.json").write_text('{"schema_version": "1", "checks": {}}')
    runner = CliRunner()
    invalid = runner.invoke(cli.app, ["report", str(tmp_path)])
    assert invalid.exit_code == 2
    assert not (tmp_path / "report.html").exists()
    missing = runner.invoke(cli.app, ["report", str(tmp_path / "missing")])
    assert missing.exit_code == 2
