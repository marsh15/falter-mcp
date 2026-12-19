import json
import sys
from pathlib import Path

from typer.testing import CliRunner

from falter.cli import app

ROOT = Path(__file__).resolve().parents[1]


def target(tmp_path: Path, script: Path, *args: str, revision: str = "auto") -> Path:
    config = tmp_path / "target.json"
    config.write_text(
        json.dumps(
            {
                "schema_version": "1",
                "id": "era",
                "command": [sys.executable, str(script), *args],
                "maintainer_owned": True,
                "protocol_revision": revision,
                "transport": "stdio",
                "execution": "native",
                "identity": "era-test",
                "budgets": {"schema_seconds": 5},
            }
        )
    )
    return config


def inspect(config: Path, bundle: Path, *options: str):
    outcome = CliRunner().invoke(app, ["run", str(config), "--output", str(bundle), *options])
    return outcome, json.loads((bundle / "result.json").read_text()) if bundle.exists() else None


def test_auto_falls_back_to_the_older_handshake_for_a_legacy_only_server(tmp_path):
    config = target(tmp_path, ROOT / "tests/fixtures/legacy_only_target.py")
    outcome, result = inspect(config, tmp_path / "bundle")
    assert outcome.exit_code == 0, outcome.output
    assert result["protocol_revision"] == "auto"
    assert result["negotiated_revisions"] == ["2025-11-25"]


def test_auto_uses_the_modern_era_when_the_server_supports_it(tmp_path):
    config = target(tmp_path, ROOT / "examples/file_writer.py", "fixed")
    outcome, result = inspect(config, tmp_path / "bundle")
    assert outcome.exit_code == 0, outcome.output
    assert result["negotiated_revisions"] == ["2026-07-28"]


def test_a_pinned_revision_is_never_changed_silently(tmp_path):
    config = target(tmp_path, ROOT / "tests/fixtures/legacy_only_target.py", revision="2026-07-28")
    outcome, result = inspect(config, tmp_path / "bundle")
    assert outcome.exit_code == 2, outcome.output
    assert result["negotiated_revisions"] == []
    assert result["checks"][0]["outcome"] == "inconclusive"


def test_era_option_overrides_the_target_and_is_recorded_for_replay(tmp_path):
    config = target(tmp_path, ROOT / "examples/file_writer.py", "fixed", revision="2025-11-25")
    outcome, result = inspect(config, tmp_path / "bundle", "--era", "2026-07-28")
    assert outcome.exit_code == 0, outcome.output
    assert result["negotiated_revisions"] == ["2026-07-28"]
    replay = json.loads((tmp_path / "bundle/replay.json").read_text())
    assert replay["target"]["protocol_revision"] == "2026-07-28"


def test_unknown_era_is_rejected_before_anything_starts(tmp_path):
    config = target(tmp_path, ROOT / "examples/file_writer.py", "fixed")
    outcome = CliRunner().invoke(
        app, ["run", str(config), "--output", str(tmp_path / "bundle"), "--era", "both"]
    )
    assert outcome.exit_code == 2
    assert not (tmp_path / "bundle").exists()
