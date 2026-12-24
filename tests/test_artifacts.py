import json
import os
import stat
from pathlib import Path

import pytest
from typer.testing import CliRunner

from falter.artifacts import (
    command_hashes,
    digest,
    load_documents,
    load_replay,
    read_json,
    redact,
    reject_embedded_secrets,
    write_bundle,
)
from falter.cli import app
from falter.models import CheckResult, Outcome, Profile, TargetConfig


def make_target(tmp_path: Path, **changes: object) -> TargetConfig:
    executable = tmp_path / "server"
    executable.write_text("server code")
    values = dict(
        schema_version="1",
        id="server",
        command=[str(executable)],
        maintainer_owned=True,
        protocol_revision="2025-11-25",
        transport="stdio",
        execution="native",
        identity="v1",
    )
    values.update(changes)
    return TargetConfig.model_validate(values)


def make_profile() -> Profile:
    return Profile.model_validate(
        dict(
            schema_version="1",
            id="profile",
            version="1",
            target_identity="v1",
            tool_allowlist=["write"],
            scenarios=[
                dict(id="one", tool="write", arguments={}, expected_files={"file": "value"})
            ],
        )
    )


def update_document(bundle: Path, name: str, data: object) -> None:
    encoded = json.dumps(data).encode()
    (bundle / name).write_bytes(encoded)
    manifest_path = bundle / "manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    manifest["sha256"][name] = digest(encoded)
    manifest_path.write_text(json.dumps(manifest))


@pytest.mark.parametrize("has_profile", [False, True])
def test_roundtrip_private_permissions_and_redaction(tmp_path, monkeypatch, has_profile):
    monkeypatch.setenv("FALTER_TEST_SECRET", "sentinel-private-value")
    target = make_target(tmp_path, env={"TOKEN": "FALTER_TEST_SECRET"})
    profile = make_profile() if has_profile else None
    bundle = tmp_path / "bundle"
    write_bundle(
        bundle, target, profile, {"message": "sentinel-private-value"}, command_hashes(target)
    )
    assert load_replay(bundle) == (target, profile)
    assert stat.S_IMODE(bundle.stat().st_mode) == 0o700
    for path in bundle.iterdir():
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert b"sentinel-private-value" not in path.read_bytes()
    assert json.loads((bundle / "result.json").read_text())["message"] == "[REDACTED]"


def test_a_configuration_that_only_resembles_a_secret_is_accepted(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgres://app:pw@localhost/app")
    monkeypatch.setenv("KEY", "-----BEGIN PRIVATE KEY-----\nMIIEvQIBADANBgkqhkiG9w0BAQ\n")
    env = {"D": "DATABASE_URL", "K": "KEY"}
    target = make_target(tmp_path, id="postgres", identity="-----BEGIN PRIVATE KEY-----", env=env)
    write_bundle(tmp_path / "bundle", target, None, {"checks": [], "evidence": []}, {})
    with pytest.raises(ValueError, match="secret"):
        reject_embedded_secrets(target, {"arguments": ["postgres://app:pw@localhost/app"]})


def test_secret_in_config_is_rejected(tmp_path, monkeypatch):
    monkeypatch.setenv("FALTER_TEST_SECRET", "sentinel-private-value")
    target = make_target(tmp_path, env={"TOKEN": "FALTER_TEST_SECRET"})
    profile = make_profile().model_copy(update={"seed_files": {"file": "sentinel-private-value"}})
    with pytest.raises(ValueError, match="environment secret"):
        write_bundle(tmp_path / "bundle", target, profile, {}, command_hashes(target))


@pytest.mark.parametrize("sentinel", ["pass", "checks", "outcome", "inspection"])
def test_secret_redaction_preserves_the_bundle_contract(tmp_path, monkeypatch, sentinel):
    monkeypatch.setenv("FALTER_TEST_SECRET", sentinel)
    target = make_target(tmp_path, env={"TOKEN": "FALTER_TEST_SECRET"})
    bundle = tmp_path / "bundle"
    check = CheckResult(
        check_id="SC001",
        outcome=Outcome.PASS,
        message="Schema is valid",
        evidence={sentinel: sentinel},
    ).model_dump(mode="json")
    result = {
        "schema_version": "1",
        "scope": "inspection",
        "exit_code": 0,
        "target_identity": "v1",
        "checks": [check],
    }
    saved = write_bundle(bundle, target, None, result, command_hashes(target))
    assert load_replay(bundle) == (target, None)
    assert saved["checks"][0]["evidence"] == {"[REDACTED]": "[REDACTED]"}
    assert load_documents(bundle)["result.json"] == saved
    card = tmp_path / "card.json"
    exported = CliRunner().invoke(app, ["scorecard", str(bundle), "--output", str(card)])
    assert exported.exit_code == 0, exported.output
    assert json.loads(card.read_text())["checks"]["passed"] == 1


def test_tampering_and_changed_script_are_rejected(tmp_path):
    script = tmp_path / "script.py"
    script.write_text("first")
    target = make_target(tmp_path)
    target = target.model_copy(update={"command": [target.command[0], str(script)]})
    bundle = tmp_path / "bundle"
    write_bundle(bundle, target, None, {}, command_hashes(target))
    script.write_text("changed")
    with pytest.raises(ValueError, match="changed"):
        load_replay(bundle)
    script.write_text("first")
    (bundle / "result.json").write_text("{}")
    with pytest.raises(ValueError, match="integrity"):
        load_replay(bundle)


@pytest.mark.parametrize(
    "manifest",
    [
        None,
        [],
        "invalid",
        {},
        {"schema_version": "1", "sha256": []},
        {"schema_version": "1", "sha256": {"replay.json": None, "result.json": "x"}},
    ],
)
def test_malformed_manifest_is_value_error(tmp_path, manifest):
    (tmp_path / "manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError):
        load_replay(tmp_path)


@pytest.mark.parametrize(
    "replay", [None, [], "invalid", {}, {"schema_version": "1", "falter_version": "invalid"}]
)
def test_malformed_replay_is_value_error(tmp_path, replay):
    target = make_target(tmp_path)
    bundle = tmp_path / "bundle"
    write_bundle(bundle, target, None, {}, command_hashes(target))
    update_document(bundle, "replay.json", replay)
    with pytest.raises(ValueError):
        load_replay(bundle)


def test_artifact_symlink_and_oversize_are_rejected(tmp_path):
    actual = tmp_path / "actual"
    actual.write_text('"long"')
    link = tmp_path / "link"
    link.symlink_to(actual)
    with pytest.raises(ValueError, match="symbolic link"):
        read_json(link)
    with pytest.raises(ValueError, match="budget"):
        read_json(actual, limit=2)


@pytest.mark.parametrize("trace", [None, {"events": []}])
def test_bundle_reader_counts_all_documents_and_manifest_against_the_budget(
    tmp_path, monkeypatch, trace
):
    target = make_target(tmp_path)
    bundle = tmp_path / "bundle"
    write_bundle(bundle, target, None, {}, command_hashes(target), trace=trace)
    sizes = [path.stat().st_size for path in bundle.iterdir()]
    budget = sum(sizes)
    monkeypatch.setattr("falter.artifacts.MAX_BUNDLE_BYTES", budget)
    assert len(load_documents(bundle)) == len(sizes) - 1

    assert max(sizes) < budget - 1
    monkeypatch.setattr("falter.artifacts.MAX_BUNDLE_BYTES", budget - 1)
    with pytest.raises(ValueError, match="byte budget"):
        load_documents(bundle)


def test_missing_or_relative_executable_rejected(tmp_path):
    target = make_target(tmp_path)
    os.unlink(target.command[0])
    with pytest.raises(OSError):
        command_hashes(target)
    with pytest.raises(ValueError, match="absolute"):
        command_hashes(target.model_copy(update={"command": ["server"]}))


def test_new_output_argument_does_not_invalidate_replay(tmp_path):
    target = make_target(tmp_path)
    output = tmp_path / "created-output"
    target = target.model_copy(update={"command": [target.command[0], str(output)]})
    bundle = tmp_path / "bundle"
    write_bundle(bundle, target, None, {}, command_hashes(target))
    output.write_text("target output")
    assert load_replay(bundle) == (target, None)


@pytest.mark.parametrize("change", ["unrelated", "missing_executable"])
def test_replay_rejects_invalid_recorded_command_paths(tmp_path, change):
    target = make_target(tmp_path)
    bundle = tmp_path / "bundle"
    write_bundle(bundle, target, None, {}, command_hashes(target))
    replay = json.loads((bundle / "replay.json").read_text())
    if change == "unrelated":
        unrelated = tmp_path / "unrelated"
        unrelated.write_text("other")
        replay["command_hashes"][str(unrelated)] = digest(unrelated.read_bytes())
    else:
        replay["command_hashes"] = {"relative": "hash"}
    update_document(bundle, "replay.json", replay)
    with pytest.raises(ValueError, match="command file identities"):
        load_replay(bundle)


def test_replay_rejects_changed_controller_identity(tmp_path, monkeypatch):
    target = make_target(tmp_path)
    bundle = tmp_path / "bundle"
    write_bundle(bundle, target, None, {}, command_hashes(target))
    monkeypatch.setattr(
        "falter.artifacts.controller_identity", lambda: {"source_sha256": "changed"}
    )
    with pytest.raises(ValueError, match="source or runtime dependencies changed"):
        load_replay(bundle)


def test_controller_identity_covers_every_source_file(tmp_path, monkeypatch):
    import falter.artifacts

    (tmp_path / "probes").mkdir()
    probe = tmp_path / "probes" / "plan.py"
    probe.write_text("A = 1")
    monkeypatch.setattr(falter.artifacts, "__file__", str(tmp_path / "artifacts.py"))
    before = falter.artifacts.controller_identity()["source_sha256"]
    probe.write_text("A = 2")
    assert falter.artifacts.controller_identity()["source_sha256"] != before


def test_a_bundle_over_budget_gives_up_raw_traffic_before_the_verdict(tmp_path, monkeypatch):
    monkeypatch.setattr("falter.artifacts.MAX_BUNDLE_BYTES", 40_000)
    result = {
        "exit_code": 1,
        "checks": [{"check_id": "B001:one", "outcome": "fail", "message": "wrong file"}],
        "evidence": [{"stderr": "why", "messages": ["\u00e9" * 9_000], "responses": ["y" * 9_000]}],
    }
    bundle = tmp_path / "bundle"
    trace = {"runs": ["\u00e9" * 5_000]}
    write_bundle(bundle, make_target(tmp_path), None, result, {}, trace=trace)
    stored = load_documents(bundle)["result.json"]
    assert stored["checks"] == result["checks"] and stored["exit_code"] == 1
    assert stored["evidence"] == [
        {"stderr": "why", "messages": [], "responses": [], "raw_omitted": 2}
    ]
    assert load_documents(bundle)["trace.json"] == trace


def test_unreadable_inputs_say_which_file_and_why(tmp_path):
    (tmp_path / "bad.json").write_text("{nope")
    (tmp_path / "link.json").symlink_to(tmp_path / "bad.json")
    for name, reason in (
        ("bad.json", "bad.json is not valid JSON"),
        ("link.json", "not a symbolic link"),
        ("", "expected a regular file"),
    ):
        with pytest.raises(ValueError, match=reason):
            read_json(tmp_path / name)


def test_a_bundle_never_contains_numbers_json_does_not_have(tmp_path):
    result = {"exit_code": 0, "checks": [], "evidence": [], "seen": [float("nan"), {"v": 1e999}]}
    write_bundle(tmp_path / "bundle", make_target(tmp_path), None, result, {})

    def refuse(token):
        raise AssertionError(token)

    text = (tmp_path / "bundle" / "result.json").read_text()
    assert json.loads(text, parse_constant=refuse)["seen"] == ["NaN", {"v": "Infinity"}]


def test_a_numeric_secret_is_hidden_when_it_is_returned_as_a_number():
    value = {"account": 8412345678901, "exit_code": 1, "port": 8080, "ok": True, "share": 0.5}
    assert redact(value, ["8412345678901", "8080", "1", "true"]) == {
        **value,
        "account": "[REDACTED]",
    }


def test_numbers_are_not_searched_when_no_secret_could_be_one(monkeypatch):
    monkeypatch.setattr("falter.artifacts.redact_text", lambda *_: pytest.fail("searched"))
    assert redact([1.5, 8412345678901], ["plain-secret", "8080"]) == [1.5, 8412345678901]


def test_a_numeric_secret_in_a_configuration_is_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("FALTER_TEST_ACCOUNT", "8412345678901")
    target = make_target(tmp_path, env={"ACCOUNT": "FALTER_TEST_ACCOUNT"})
    data = make_profile().model_dump()
    reject_embedded_secrets(target, Profile.model_validate(data))
    data["scenarios"][0]["arguments"] = {"account": 8412345678901}
    with pytest.raises(ValueError, match="environment secret"):
        reject_embedded_secrets(target, Profile.model_validate(data))
