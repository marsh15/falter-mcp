import asyncio
import os
import sys
from pathlib import Path

import pytest

from falter.fixtures import FileFixture
from falter.models import TargetConfig
from falter.transport import BudgetExceeded, NativeSession

FIXTURE = Path(__file__).parent / "fixtures" / "transport_target.py"


def test_a_snapshot_changes_when_a_file_is_added_removed_or_edited():
    with FileFixture({"a.txt": "one", "dir/b.txt": "two"}) as fixture:
        first = fixture.snapshot()
        assert set(first) == {"a.txt", "dir", "dir/b.txt"}
        assert fixture.snapshot() == first
        (fixture.root / "a.txt").write_text("changed")
        assert fixture.snapshot() != first
        (fixture.root / "a.txt").write_text("one")
        assert fixture.snapshot() == first
        (fixture.root / "new.txt").write_text("x")
        assert fixture.snapshot() != first
        (fixture.root / "new.txt").unlink()
        (fixture.root / "dir/b.txt").unlink()
        assert fixture.snapshot() != first


def test_a_snapshot_records_symlinks_without_following_them(tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("outside")
    with FileFixture({"a.txt": "one"}) as fixture:
        os.symlink(secret, fixture.root / "link")
        before = fixture.snapshot()
        assert before["link"] == f"link:{secret}"
        secret.write_text("outside, edited")
        assert fixture.snapshot() == before
        os.symlink("a.txt", fixture.root / "relative")
        assert fixture.snapshot()["relative"] == "link:a.txt"


def test_a_snapshot_never_holds_file_contents():
    with FileFixture({"a.txt": "very private text"}) as fixture:
        assert "private" not in str(fixture.snapshot())


def test_snapshot_limits_are_enforced():
    with FileFixture({"a": "1", "b": "2", "c": "3"}) as fixture:
        with pytest.raises(ValueError, match="entry"):
            fixture.snapshot(max_entries=2)
        with pytest.raises(ValueError, match="byte"):
            fixture.snapshot(max_bytes=2)


def test_a_snapshot_needs_an_active_fixture():
    with pytest.raises(RuntimeError):
        FileFixture({}).snapshot()


def target(mode: str) -> TargetConfig:
    return TargetConfig.model_validate(
        {
            "schema_version": "1",
            "id": "live",
            "command": [sys.executable, str(FIXTURE), mode],
            "maintainer_owned": True,
            "protocol_revision": "2025-11-25",
            "transport": "stdio",
            "execution": "native",
            "identity": "live-test",
            "budgets": {"startup_seconds": 10},
        }
    )


def test_a_running_server_is_responsive_and_has_no_exit_code():
    async def scenario():
        async with NativeSession(target("normal"), Path(".")) as session:
            await session.initialize()
            return await session.responsive(), session.exit_code

    assert asyncio.run(scenario()) == (True, None)


def test_a_server_that_does_not_answer_in_time_is_not_responsive():
    async def scenario():
        async with NativeSession(target("hang"), Path(".")) as session:
            return await session.responsive(timeout=0.5)

    assert asyncio.run(scenario()) is False


def test_harness_rpc_exhaustion_does_not_measure_server_liveness():
    config = target("normal")
    config.budgets.rpc_calls = 1

    async def scenario():
        async with NativeSession(config, Path(".")) as session:
            await session.initialize()
            with pytest.raises(BudgetExceeded, match="RPC call budget"):
                await session.responsive()
            with pytest.raises(BudgetExceeded, match="RPC call budget"):
                await session.probe_unknown_method()
            assert session.rpc_calls == 1

    asyncio.run(scenario())


def test_a_diff_names_what_was_removed_added_and_modified():
    from falter.fixtures import diff_snapshots

    before = {"keep": "file:1", "gone": "file:2", "edit": "file:3"}
    after = {"keep": "file:1", "new": "file:4", "edit": "file:9"}
    assert diff_snapshots(before, after) == ["removed:gone", "added:new", "modified:edit"]
    assert diff_snapshots(before, before) == []
    assert len(diff_snapshots({}, {str(i): "x" for i in range(100)}, limit=5)) == 5


def test_a_fixture_can_be_seeded_with_symlinks_that_stay_relative():
    with FileFixture(
        {"outer/secret.txt": "s", "root/a.txt": "a"}, {"root/link": "../outer"}
    ) as fixture:
        link = fixture.root / "root" / "link"
        assert link.is_symlink() and os.readlink(link) == "../outer"
        assert (link / "secret.txt").read_text() == "s"
        assert fixture.snapshot()["root/link"] == "link:../outer"


def test_unsafe_symlink_seeds_are_rejected():
    for links in ({"link": "/etc/passwd"}, {"../up": "x"}, {"/abs": "x"}, {"link": ""}):
        with pytest.raises(ValueError):
            FileFixture({}, links)
