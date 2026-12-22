"""Exit 1 is reserved for a required check that failed."""

import json
import os
from pathlib import Path

import pytest
from typer.testing import CliRunner

from falter.artifacts import digest
from falter.cli import app
from falter.models import Profile, TargetConfig


def bundle(directory: Path, result: object, replay: object, trace: object | None = None) -> Path:
    directory.mkdir()
    documents = {"result.json": result, "replay.json": replay}
    if trace is not None:
        documents["trace.json"] = trace
    hashes = {}
    for name, value in documents.items():
        data = json.dumps(value).encode()
        (directory / name).write_bytes(data)
        hashes[name] = digest(data)
    (directory / "manifest.json").write_text(json.dumps({"schema_version": "1", "sha256": hashes}))
    return directory


@pytest.mark.parametrize(
    "arguments",
    [
        ["replay", "BUNDLE", "--trust-target"],
        ["replay", "BUNDLE", "--reevaluate"],
        ["repro", "BUNDLE", "12345678", "--trust-target"],
        ["report", "BUNDLE"],
        ["scorecard", "BUNDLE", "--output", "CARD"],
    ],
)
def test_a_bundle_of_the_wrong_shape_is_an_error_not_a_finding(tmp_path: Path, arguments):
    wrong = bundle(tmp_path / "bundle", [], [], [])
    names = {"BUNDLE": str(wrong), "CARD": str(tmp_path / "card.json")}
    outcome = CliRunner().invoke(app, [names.get(item, item) for item in arguments])
    assert outcome.exit_code == 2, outcome.output
    assert "Traceback" not in outcome.output and " error: " in outcome.output


def test_a_config_nested_too_deeply_is_a_configuration_error(tmp_path: Path):
    config = tmp_path / "deep.json"
    config.write_text("[" * 200_000)
    outcome = CliRunner().invoke(app, ["validate", str(config)])
    assert outcome.exit_code == 2 and "nested too deeply" in outcome.output


@pytest.mark.parametrize(("raised", "code"), [(RuntimeError("bug"), 2), (KeyboardInterrupt(), 130)])
def test_an_unexpected_failure_never_exits_one(tmp_path: Path, monkeypatch, raised, code):
    def broken(output):
        raise raised

    monkeypatch.setattr("falter.schemas.export_schemas", broken)
    outcome = CliRunner().invoke(app, ["schemas", "--output", str(tmp_path / "out")])
    assert outcome.exit_code == code
    assert ("defect in Falter" in outcome.output) == (code == 2)


TARGET = {
    "schema_version": "1",
    "id": "t",
    "command": ["/bin/cat"],
    "maintainer_owned": True,
    "protocol_revision": "2025-11-25",
    "transport": "stdio",
    "execution": "native",
    "identity": "t@1",
}


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
def test_an_unwritable_output_location_is_refused_before_the_run(tmp_path: Path, monkeypatch):
    target = tmp_path / "target.json"
    target.write_text(json.dumps(TARGET))
    locked = tmp_path / "locked"
    locked.mkdir(mode=0o500)

    async def run(*args):
        raise AssertionError("the target was started")

    monkeypatch.setattr("falter.runner.run", run)
    outcome = CliRunner().invoke(app, ["run", str(target), "--output", str(locked / "a" / "b")])
    assert outcome.exit_code == 2 and "cannot create the output directory" in outcome.output


def test_an_embedded_secret_is_refused_before_any_tool_is_called(tmp_path: Path, monkeypatch):
    import asyncio

    import falter.runner

    async def execute(*args):
        raise AssertionError("the target was started")

    monkeypatch.setattr(falter.runner, "execute_case", execute)
    monkeypatch.setenv("FALTER_TEST_SECRET", "literal-secret")
    target = TargetConfig.model_validate({**TARGET, "env": {"TOKEN": "FALTER_TEST_SECRET"}})
    scenario = {"id": "s", "tool": "t", "arguments": {"a": "literal-secret"}, "output_only": True}
    profile = Profile.model_validate(
        {
            "schema_version": "1",
            "id": "p",
            "version": "1",
            "target_identity": "t@1",
            "tool_allowlist": ["t"],
            "scenarios": [scenario],
        }
    )
    with pytest.raises(ValueError, match="environment secret"):
        asyncio.run(falter.runner.run(target, profile, tmp_path / "out"))
