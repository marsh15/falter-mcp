import os
from pathlib import Path

import pytest

from falter.fixtures import FileFixture


def test_observe_missing_and_seeded_files():
    with FileFixture({"nested/seed.txt": "hello"}) as fixture:
        assert fixture.observe({"nested/seed.txt": "", "missing/file": ""}) == {
            "nested/seed.txt": "hello",
            "missing/file": None,
        }
        root = fixture.root
    assert not root.exists()


def test_seed_entries_cannot_have_a_symlink_as_a_parent():
    with pytest.raises(ValueError, match="use a file or symlink as a directory"):
        FileFixture({}, {"alias": "real", "alias/nested": "item"})


def test_fresh_fixture_resets_state():
    fixture = FileFixture({"file": "original"})
    with fixture:
        first = fixture.root
        (first / "file").write_text("changed")
    with fixture:
        assert fixture.root != first
        assert fixture.observe({"file": ""}) == {"file": "original"}


@pytest.mark.parametrize(
    "name", ["../escape", "/absolute", "a/../b", "a//b", "a\\b", "C:/file", "."]
)
def test_rejects_invalid_paths(name):
    with pytest.raises(ValueError):
        FileFixture({name: "x"})
    with FileFixture({}) as fixture, pytest.raises(ValueError):
        fixture.observe({name: ""})


def test_rejects_symlink_escape(tmp_path: Path):
    outside = tmp_path / "secret"
    outside.write_text("secret")
    with FileFixture({}) as fixture:
        (fixture.root / "link").symlink_to(outside)
        with pytest.raises(OSError):
            fixture.observe({"link": ""})
        (fixture.root / "dir").symlink_to(tmp_path, target_is_directory=True)
        with pytest.raises(OSError):
            fixture.observe({"dir/secret": ""})


def test_rejects_oversized_nonregular_and_invalid_utf8():
    with FileFixture({"large": "abcd"}) as fixture:
        with pytest.raises(ValueError):
            fixture.observe({"large": ""}, max_bytes=3)
        os.mkdir(fixture.root / "directory")
        with pytest.raises(ValueError):
            fixture.observe({"directory": ""})
        (fixture.root / "invalid").write_bytes(b"\xff")
        with pytest.raises(UnicodeDecodeError):
            fixture.observe({"invalid": ""})


def test_absence_assertion_observes_existing_and_missing_files():
    with FileFixture({"existing": "value"}) as fixture:
        assert fixture.observe({"existing": None, "missing": None}) == {
            "existing": "value",
            "missing": None,
        }
        with pytest.raises(ValueError):
            fixture.observe({"bad\0name": None})


def test_recorded_changes_keep_outside_root_changes_ahead_of_the_limit():
    from falter.auto import MAX_RECORDED_CHANGES, _bounded_changes
    from falter.fixtures import diff_snapshots

    before = {f"root/f{i:03}.txt": "file:a" for i in range(MAX_RECORDED_CHANGES + 10)}
    after = {"zz-outside.txt": "file:b"}  # every seeded file removed, then one written outside
    changes = diff_snapshots(before, after, limit=None)
    assert len(diff_snapshots(before, after)) == 50 and "added:zz-outside.txt" in changes
    kept, omitted = _bounded_changes(changes, "/work/root")
    assert kept[0] == "added:zz-outside.txt"
    assert len(kept) == MAX_RECORDED_CHANGES and omitted == 11
    assert _bounded_changes(changes[:3], None) == (changes[:3], 0)


def test_seeding_never_follows_a_symlink_that_differs_from_a_directory_only_in_case(
    tmp_path, monkeypatch
):
    import tempfile

    # On a case-insensitive filesystem `a/evil` walks through the link `A`, which points out of
    # the fixture. Nothing may be created outside it, whatever the filesystem.
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    fixture = FileFixture({}, {"A": "..", "a/evil": "planted"})
    try:
        with fixture:
            assert (fixture.root / "a" / "evil").is_symlink()
    except (OSError, ValueError):
        pass
    assert not (tmp_path / "evil").is_symlink() and not (tmp_path / "evil").exists()
