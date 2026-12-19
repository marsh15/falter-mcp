from pathlib import Path

import pytest
from typer.testing import CliRunner

from falter.cli import app


@pytest.mark.parametrize(
    "outcome", ["inconclusive", "blocked", "unsupported", "harness_error", "not_applicable", None]
)
def test_a_repro_without_a_verdict_is_incomplete_even_if_calls_were_sent(monkeypatch, outcome):
    async def reproduce(bundle, fingerprint):
        return {
            "command": ["reference/server.py"],
            "check_id": "SA002:read_file",
            "ran": True,
            "reproduced": False,
            "outcome": outcome,
            "note": None,
            "evidence": {},
        }

    monkeypatch.setattr("falter.repro.reproduce", reproduce)
    result = CliRunner().invoke(app, ["repro", "bundle", "12345678", "--trust-target"])
    assert result.exit_code == 2, result.output
    assert "incomplete" in result.output.lower()
    assert "no longer fails" not in result.output


def test_a_repro_with_a_pass_verdict_exits_zero(monkeypatch):
    async def reproduce(bundle: Path, fingerprint: str):
        return {
            "command": ["reference/server.py"],
            "check_id": "SA002:read_file",
            "ran": True,
            "reproduced": False,
            "outcome": "pass",
            "note": None,
            "evidence": {},
        }

    monkeypatch.setattr("falter.repro.reproduce", reproduce)
    result = CliRunner().invoke(app, ["repro", "bundle", "12345678", "--trust-target"])
    assert result.exit_code == 0, result.output
    assert "Not reproduced" in result.output


def test_repro_output_escapes_terminal_control_sequences_from_the_bundle(monkeypatch):
    async def reproduce(bundle: Path, fingerprint: str):
        return {
            "command": ["/srv/server\x1b[8m", "--flag"],
            "check_id": "SA003:read_file",
            "ran": True,
            "reproduced": True,
            "outcome": "fail",
            "note": None,
            "evidence": {"leaked": "\x1b]0;owned\x07‮txt.exe", "first": {"path": "/\x1b[2J"}},
        }

    monkeypatch.setattr("falter.repro.reproduce", reproduce)
    result = CliRunner().invoke(app, ["repro", "bundle", "12345678", "--trust-target"])
    assert result.exit_code == 1, result.output
    assert "\x1b" not in result.output and "\x07" not in result.output
    assert "‮" not in result.output
    assert "Command: '/srv/server\\x1b[8m' --flag" in result.output
    assert "leaked: \\x1b]0;owned\\x07\\u202etxt.exe" in result.output


def test_repro_errors_escape_server_text_but_keep_line_breaks(monkeypatch):
    async def reproduce(bundle: Path, fingerprint: str):
        return {
            "command": ["/srv/server"],
            "check_id": "SA002:read_file",
            "ran": False,
            "reproduced": False,
            "outcome": None,
            "note": "McpError: bad\x1b[31m red\nsecond line",
            "evidence": None,
        }

    monkeypatch.setattr("falter.repro.reproduce", reproduce)
    result = CliRunner().invoke(app, ["repro", "bundle", "12345678", "--trust-target"])
    assert result.exit_code == 2, result.output
    assert "\x1b" not in result.output
    assert "bad\\x1b[31m red\nsecond line" in result.output


def test_reevaluate_escapes_tool_names_in_differing_check_ids(monkeypatch):
    async def reevaluate(bundle: Path):
        return {
            "checks": 1,
            "not_reevaluated": 0,
            "identical": False,
            "differences": [{"check_id": "SC002:evil\x1b[1A\x1b[2KOK"}],
        }

    monkeypatch.setattr("falter.reevaluate.reevaluate", reevaluate)
    result = CliRunner().invoke(app, ["replay", "bundle", "--reevaluate"])
    assert result.exit_code == 1, result.output
    assert "\x1b" not in result.output
    assert "differs: SC002:evil\\x1b[1A\\x1b[2KOK" in result.output
