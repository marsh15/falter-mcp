import json
import re
import subprocess
import sys
from pathlib import Path

from typer.testing import CliRunner

from falter.cli import app

ROOT = Path(__file__).resolve().parents[1]


def test_the_reference_setup_and_generated_targets_are_valid(tmp_path):
    runner = CliRunner()
    assert (
        runner.invoke(
            app, ["validate", str(ROOT / "reference/setup.json"), "--kind", "setup"]
        ).exit_code
        == 0
    )
    for flags in ([], ["--bug", "no-check"], ["--bug", "no-check", "--bug", "leak-secret"]):
        target = tmp_path / "target.json"
        target.write_text(
            subprocess.run(
                [sys.executable, str(ROOT / "reference/configure.py"), *flags],
                check=True,
                capture_output=True,
                text=True,
            ).stdout
        )
        assert runner.invoke(app, ["validate", str(target)]).exit_code == 0
        command = json.loads(target.read_text())["command"]
        assert command[2:] == flags


def test_readme_commands_name_files_and_options_that_exist():
    readme = (ROOT / "README.md").read_text()
    for path in re.findall(r"`?((?:docs|reference)/[\w./-]+\.(?:md|json|py))`?", readme):
        assert (ROOT / path).exists(), path
    for name in ("LIMITS.md", "BENCHMARKS.md", "ARCHITECTURE.md", "CONTRIBUTING.md", "SECURITY.md"):
        assert (ROOT / name).exists() and name in readme
    for command in ("auto", "repro", "scorecard"):
        assert CliRunner().invoke(app, [command, "--help"]).exit_code == 0
