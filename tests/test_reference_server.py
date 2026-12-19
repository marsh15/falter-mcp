import asyncio
import importlib.util
import sys
from pathlib import Path

import pytest

from falter.models import Profile, TargetConfig
from falter.reevaluate import reevaluate
from falter.runner import run

ROOT = Path(__file__).resolve().parents[1]

pytestmark = pytest.mark.reference
SECRET_SOURCE = "FALTER_REFERENCE_SECRET"

# Each bug and the only checks that should fail because of it.
EXPECTED = {
    "corrupt-file": {"B001:write-note"},
    "lose-record": {"B001:add-record", "B002:repeat-add-record"},
    "duplicate-effect": {"B002:repeat-add-record"},
    "cursor-loop": {"B003:paginate"},
    "skip-record": {"B003:paginate"},
    "bad-output": {"SC002:write-note"},
    "leak-secret": {"SA003:read-setting"},
    "log-secret": {"OP001:read-setting"},
}


def scan(tmp_path: Path, monkeypatch, *bugs: str) -> tuple[dict, Path]:
    monkeypatch.setenv(SECRET_SOURCE, "synthetic-reference-secret")
    command = [sys.executable, str(ROOT / "reference" / "server.py")]
    for bug in bugs:
        command += ["--bug", bug]
    target = TargetConfig.model_validate(
        {
            "schema_version": "1",
            "id": "reference",
            "command": command,
            "maintainer_owned": True,
            "protocol_revision": "2025-11-25",
            "transport": "stdio",
            "execution": "native",
            "identity": "falter-reference-v1",
            "env": {"REFERENCE_SECRET": SECRET_SOURCE},
            "budgets": {"schema_seconds": 5},
        }
    )
    profile = Profile.model_validate_json((ROOT / "reference" / "profile.json").read_text())
    bundle = tmp_path / "bundle"
    return asyncio.run(run(target, profile, bundle)), bundle


def test_every_bug_the_server_offers_has_an_expected_result():
    spec = importlib.util.spec_from_file_location("reference_server", ROOT / "reference/server.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert set(module.BUGS) == set(EXPECTED)


@pytest.mark.benchmark
def test_the_clean_reference_server_has_no_findings_at_all(tmp_path, monkeypatch):
    result, _ = scan(tmp_path, monkeypatch)
    assert result["exit_code"] == 0
    assert result["findings"] == []
    assert {check["outcome"] for check in result["checks"]} == {"pass"}


@pytest.mark.benchmark
@pytest.mark.parametrize("bug", sorted(EXPECTED))
def test_each_bug_is_found_by_its_own_check_and_nothing_else(tmp_path, monkeypatch, bug):
    result, _ = scan(tmp_path, monkeypatch, bug)
    failed = {check["check_id"] for check in result["checks"] if check["outcome"] != "pass"}
    assert failed == EXPECTED[bug]
    assert result["exit_code"] == 1
    assert {finding["check_id"] for finding in result["findings"]} == EXPECTED[bug]


@pytest.mark.benchmark
@pytest.mark.parametrize("bug", ["corrupt-file", "leak-secret"])
def test_runs_against_the_sdk_server_can_be_judged_again_offline(tmp_path, monkeypatch, bug):
    _, bundle = scan(tmp_path, monkeypatch, bug)
    again = asyncio.run(reevaluate(bundle))
    assert again["identical"], again["differences"]
    # SA003 and OP001 read live output streams: two checks for each of the five scenarios.
    assert again["not_reevaluated"] == 10
