import json
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from falter.artifacts import digest, load_documents
from falter.cli import app
from falter.shortening import shortened_result, shortened_trace

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"

# kind, mode, revision, profile (None means inspection only)
RUNS = [
    ("file", "fixed", "2025-11-25", "profile.json"),
    ("file", "broken", "2025-11-25", "profile.json"),
    ("file", "invalid-output", "2025-11-25", "profile.json"),
    ("file", "fixed", "2026-07-28", None),
    ("state", "fixed", "2026-07-28", "state-profile.json"),
    ("state", "wrong-read", "2025-11-25", "state-workflow-profile.json"),
    ("state", "duplicate-effect", "2025-11-25", "idempotency-profile.json"),
    ("state", "cursor-loop", "2025-11-25", "pagination-profile.json"),
    ("fetch", "fixed", "2025-11-25", "fetch-profile.json"),
]


def make_bundle(
    tmp_path: Path,
    kind: str,
    mode: str,
    revision: str,
    profile: str | None,
    expected: tuple[int, ...] = (0, 1),
) -> Path:
    target = tmp_path / "target.json"
    target.write_text(
        subprocess.run(
            [
                sys.executable,
                str(EXAMPLES / "configure_demo.py"),
                mode,
                "--kind",
                kind,
                "--revision",
                revision,
            ],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
    )
    bundle = tmp_path / "bundle"
    arguments = ["run", str(target), "--output", str(bundle)]
    if profile:
        arguments += ["--profile", str(EXAMPLES / profile), "--exercise"]
    run = CliRunner().invoke(app, arguments)
    assert run.exit_code in expected, run.output
    return bundle


def reevaluate(bundle: Path):
    return CliRunner().invoke(app, ["replay", "--reevaluate", str(bundle)])


def rewrite(bundle: Path, name: str, document: dict) -> None:
    payload = (json.dumps(document, indent=2) + "\n").encode()
    (bundle / name).write_bytes(payload)
    manifest = json.loads((bundle / "manifest.json").read_text())
    manifest["sha256"][name] = digest(payload)
    (bundle / "manifest.json").write_text(json.dumps(manifest))


@pytest.mark.parametrize(("kind", "mode", "revision", "profile"), RUNS)
def test_a_shortened_run_is_never_called_different(tmp_path, kind, mode, revision, profile):
    bundle = make_bundle(tmp_path, kind, mode, revision, profile)
    stored = load_documents(bundle)
    rewrite(bundle, "result.json", shortened_result(stored["result.json"], 40))
    rewrite(bundle, "trace.json", shortened_trace(stored["trace.json"], 40, True))
    outcome = reevaluate(bundle)
    assert outcome.exit_code == 2, outcome.output
    assert "incomplete" in outcome.output and "differs" not in outcome.output
    assert "rests on redacted or shortened content" in outcome.output


def test_a_shortened_run_never_reports_fewer_than_no_checks(tmp_path):
    bundle = make_bundle(tmp_path, *RUNS[0])
    stored = load_documents(bundle)
    # Judging a shortened trace can give checks the run did not have.
    rewrite(bundle, "result.json", {**stored["result.json"], "checks": []})
    rewrite(bundle, "trace.json", {**stored["trace.json"], "shortened_over_bytes": 1024})
    assert "Re-evaluated 0 checks" in reevaluate(bundle).output
    # The same verdict can be stored as a check and as one that was not confirmed.
    check = {**stored["result.json"]["checks"][0], "message": "changed"}
    rewrite(
        bundle, "result.json", {**stored["result.json"], "checks": [check], "unconfirmed": [check]}
    )
    assert "Re-evaluated 0 checks" in reevaluate(bundle).output


@pytest.mark.parametrize(("kind", "mode", "revision", "profile"), RUNS)
def test_stored_verdicts_are_reproduced_without_starting_a_target(
    tmp_path, kind, mode, revision, profile
):
    bundle = make_bundle(tmp_path, kind, mode, revision, profile)
    outcome = reevaluate(bundle)
    assert outcome.exit_code == 0, outcome.output
    assert "identical" in outcome.output


def test_a_changed_trace_is_reported_as_a_different_verdict(tmp_path):
    bundle = make_bundle(tmp_path, "file", "fixed", "2025-11-25", "profile.json")
    trace = json.loads((bundle / "trace.json").read_text())
    trace["cases"][0]["fixture_state"][2] = {"note.txt": "tampered"}
    rewrite(bundle, "trace.json", trace)
    outcome = reevaluate(bundle)
    assert outcome.exit_code == 1
    assert "DIFFERENT" in outcome.output


def test_recorded_fixture_error_survives_offline_evaluation(tmp_path, monkeypatch):
    def observe(*args):
        raise OSError("fixture read failed")

    monkeypatch.setattr("falter.executor.observe", observe)
    bundle = make_bundle(tmp_path, "file", "fixed", "2025-11-25", "profile.json", (2,))
    stored = json.loads((bundle / "result.json").read_text())
    assert stored["checks"][0]["outcome"] == "inconclusive"
    assert "fixture read failed" in stored["checks"][0]["message"]
    outcome = reevaluate(bundle)
    assert outcome.exit_code == 0 and "identical" in outcome.output


def test_a_bundle_without_a_trace_cannot_be_reevaluated(tmp_path):
    bundle = make_bundle(tmp_path, "file", "fixed", "2025-11-25", "profile.json")
    (bundle / "trace.json").unlink()
    manifest = json.loads((bundle / "manifest.json").read_text())
    del manifest["sha256"]["trace.json"]
    (bundle / "manifest.json").write_text(json.dumps(manifest))
    outcome = reevaluate(bundle)
    assert outcome.exit_code == 2
    assert "no trace" in outcome.output


def test_a_modified_bundle_fails_the_integrity_check(tmp_path):
    bundle = make_bundle(tmp_path, "file", "fixed", "2025-11-25", "profile.json")
    with (bundle / "trace.json").open("a") as stored:
        stored.write(" ")
    assert reevaluate(bundle).exit_code == 2


def test_bundles_with_a_trace_still_load_for_strict_replay(tmp_path):
    bundle = make_bundle(tmp_path, "file", "fixed", "2025-11-25", "profile.json")
    replayed = CliRunner().invoke(
        app, ["replay", str(bundle), "--trust-target", "--output", str(tmp_path / "again")]
    )
    assert replayed.exit_code == 0, replayed.output


def test_a_call_blocked_before_it_was_made_is_reproduced_from_the_trace(tmp_path):
    # The approved tool does not exist on the server, so the case stops at a "gate" check.
    profile = json.loads((EXAMPLES / "profile.json").read_text())
    profile["tool_allowlist"] = ["missing_tool"]
    profile["scenarios"][0]["tool"] = "missing_tool"
    changed = tmp_path / "profile.json"
    changed.write_text(json.dumps(profile))
    target = tmp_path / "target.json"
    target.write_text(
        subprocess.run(
            [sys.executable, str(EXAMPLES / "configure_demo.py"), "fixed"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
    )
    bundle = tmp_path / "bundle"
    run = CliRunner().invoke(
        app,
        ["run", str(target), "--profile", str(changed), "--exercise", "--output", str(bundle)],
    )
    assert run.exit_code == 2, run.output
    stored = json.loads((bundle / "result.json").read_text())
    assert stored["checks"][0]["outcome"] == "blocked"
    outcome = reevaluate(bundle)
    assert outcome.exit_code == 0, outcome.output
    assert "identical" in outcome.output


def test_a_bundles_budgets_are_held_to_local_ceilings_before_re_evaluation():
    from falter.models import TargetConfig
    from falter.reevaluate import LOCAL_CEILINGS, _locally_bounded

    base = {
        "schema_version": "1",
        "id": "t",
        "command": ["/bin/true"],
        "maintainer_owned": True,
        "protocol_revision": "auto",
        "transport": "stdio",
        "execution": "native",
        "identity": "t",
    }
    huge = {name: 10**9 for name in LOCAL_CEILINGS}
    bounded = _locally_bounded(TargetConfig.model_validate({**base, "budgets": huge}))
    for name, ceiling in LOCAL_CEILINGS.items():
        assert getattr(bounded.budgets, name) == ceiling
    small = _locally_bounded(
        TargetConfig.model_validate({**base, "budgets": {"schema_seconds": 2}})
    )
    assert small.budgets.schema_seconds == 2 and small.budgets.schema_depth == 64
    assert isinstance(bounded.budgets.schema_depth, int)
