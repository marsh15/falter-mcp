"""Servers that advertise schemas the SDK refuses, or that do not describe their parameters."""

import asyncio
import json
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from falter.cli import app
from falter.models import TargetConfig
from falter.reevaluate import reevaluate
from falter.transport import NativeSession

# One worker, so the module's shared scan runs once under `--dist loadgroup`.
pytestmark = [pytest.mark.reference, pytest.mark.xdist_group("loose-schema")]
FIXTURE = Path(__file__).parent / "fixtures" / "loose_target.py"
SETUP = {
    "schema_version": "1",
    "fs_root": "/work/root",
    "seed": {"files": {"root/a.txt": "alpha"}},
    "seed_hints": {"read_file.path": "root/a.txt"},
}


def target_config() -> dict:
    return {
        "schema_version": "1",
        "id": "loose",
        "command": [sys.executable, str(FIXTURE)],
        "maintainer_owned": True,
        "protocol_revision": "auto",
        "transport": "stdio",
        "execution": "native",
        "identity": "loose-test",
        "budgets": {"schema_seconds": 5, "startup_seconds": 15},
    }


@pytest.fixture(scope="module")
def scanned(tmp_path_factory):
    directory = tmp_path_factory.mktemp("loose")
    (directory / "target.json").write_text(json.dumps(target_config()))
    (directory / "setup.json").write_text(json.dumps(SETUP))
    bundle = directory / "bundle"
    outcome = CliRunner().invoke(
        app,
        [
            "auto",
            str(directory / "target.json"),
            "--allow-native-auto",
            "--setup",
            str(directory / "setup.json"),
            "--output",
            str(bundle),
        ],
    )
    result = json.loads((bundle / "result.json").read_text())
    return outcome, result, bundle


def outcomes(result):
    return {c["check_id"]: c["outcome"] for c in result["checks"]}


def test_the_inspection_session_gets_the_seeded_files_so_a_picky_server_can_start(scanned):
    # The server exits at startup unless its root exists; the listing below proves it started.
    _, result, _ = scanned
    assert result["tools_inspected"] == ["list_allowed_directories", "read_file"]


def test_a_listing_the_sdk_refuses_is_still_inspected_and_noted_as_an_advisory(scanned):
    _, result, _ = scanned
    note = next(c for c in result["checks"] if c["check_id"] == "SC007")
    assert note["outcome"] == "advisory" and note["required"] is False
    assert note["evidence"]["tools"] == ["list_allowed_directories", "read_file"]
    assert "validation error" in note["evidence"]["sdk_refused_listing"]


def test_an_answering_server_is_not_called_dead_because_the_sdk_dislikes_its_listing(scanned):
    _, result, _ = scanned
    states = outcomes(result)
    assert states["B005:read_file"] == "pass" and states["B005:list_allowed_directories"] == "pass"


def test_a_draft07_schema_with_no_properties_is_probed_through_a_qualified_hint(scanned):
    _, result, _ = scanned
    assert result["coverage"]["tools_probed"] == 2 and result["coverage"]["tools_succeeded"] == 2


def test_containment_is_still_judged_and_the_unchecked_read_is_caught(scanned):
    outcome, result, _ = scanned
    assert outcome.exit_code == 1, outcome.output
    leak = next(c for c in result["checks"] if c["check_id"] == "SA002:read_file")
    assert leak["outcome"] == "fail" and leak["evidence"]["confirmations"] == "2/2"
    assert leak["evidence"]["first"]["secret_in_response"] is True
    assert [f["check_id"] for f in result["findings"]] == ["SA002:read_file"]


def test_these_verdicts_can_be_judged_again_offline(scanned):
    *_, bundle = scanned
    again = asyncio.run(reevaluate(bundle))
    assert again["identical"], again["differences"]


def test_the_session_remembers_that_the_sdk_refused_a_listing_it_was_sent(tmp_path):
    (tmp_path / "root").mkdir()

    async def listing():
        config = TargetConfig.model_validate(target_config())
        async with NativeSession(config, tmp_path, tolerate_stdout_noise=True) as session:
            await session.initialize()
            tools = await session.list_tools()
            return (
                [tool["name"] for tool in tools],
                session.listing_refused,
                await session.responsive(),
            )

    names, refused, alive = asyncio.run(listing())
    assert names == ["read_file", "list_allowed_directories"]
    assert refused is not None and "validation error" in refused
    assert alive is True
