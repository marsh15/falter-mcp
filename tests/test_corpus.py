import asyncio
import json
import stat

import pytest

from falter.corpus import run_corpus


def setup_files(tmp_path, entries):
    target = {
        "schema_version": "1",
        "id": "t",
        "command": ["/bin/true"],
        "maintainer_owned": True,
        "protocol_revision": "2025-11-25",
        "transport": "stdio",
        "execution": "native",
        "identity": "id",
    }
    (tmp_path / "target.json").write_text(json.dumps(target))
    manifest = tmp_path / "corpus.json"
    manifest.write_text(
        json.dumps({"schema_version": "1", "id": "c", "reviewed": True, "entries": entries})
    )
    return manifest


@pytest.mark.parametrize(
    "entries",
    [
        [{"id": "x", "target": "../outside"}],
        [{"id": "x", "target": "target.json"}, {"id": "x", "target": "target.json"}],
        [{"id": "x", "target": "target.json", "profile": "profile.json"}],
        [{"id": "x", "target": "target.json", "exercise": True}],
    ],
)
def test_invalid_manifest_rejected(tmp_path, entries):
    with pytest.raises(ValueError):
        asyncio.run(run_corpus(setup_files(tmp_path, entries), tmp_path / "out"))
    assert not (tmp_path / "out").exists()


def test_all_entries_prevalidated_and_symlink_escape_rejected(tmp_path, monkeypatch):
    import falter.runner

    called = []

    async def fake(*args):
        called.append(args)
        return {"exit_code": 0}

    monkeypatch.setattr(falter.runner, "run", fake)
    outside = tmp_path.parent / (tmp_path.name + "-outside.json")
    outside.write_text("{}")
    (tmp_path / "escape").symlink_to(outside)
    manifest = setup_files(
        tmp_path, [{"id": "first", "target": "target.json"}, {"id": "second", "target": "escape"}]
    )
    with pytest.raises(ValueError, match="escapes"):
        asyncio.run(run_corpus(manifest, tmp_path / "out"))
    assert called == []


def test_sequential_aggregation_and_private_output(tmp_path, monkeypatch):
    import falter.runner

    statuses = iter([1, 0, 2])
    calls = []

    async def fake(target, profile, output):
        calls.append(output.name)
        output.mkdir(mode=0o700)
        return {"exit_code": next(statuses)}

    monkeypatch.setattr(falter.runner, "run", fake)
    manifest = setup_files(tmp_path, [{"id": str(i), "target": "target.json"} for i in range(3)])
    output = tmp_path / "out"
    result = asyncio.run(run_corpus(manifest, output))
    assert calls == ["entry-0001", "entry-0002", "entry-0003"]
    assert result["exit_code"] == 2
    assert stat.S_IMODE(output.stat().st_mode) == 0o700
    assert stat.S_IMODE((output / "corpus-result.json").stat().st_mode) == 0o600
    assert all(not entry["artifact"].startswith("/") for entry in result["entries"])
