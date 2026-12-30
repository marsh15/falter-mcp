import pytest


def pytest_addoption(parser):
    parser.addoption("--shard", help="K/N: run only the Kth of N equal parts, for parallel CI jobs")


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config, items):
    """Deal the tests that -m and -k left over to the shards in turn.

    Tests in one xdist_group share an expensive fixture, so they stay together.
    """
    if (shard := config.getoption("--shard")) is None:
        return
    part, _, parts = shard.partition("/")
    if not (part.isdecimal() and parts.isdecimal() and 1 <= int(part) <= int(parts)):
        raise pytest.UsageError(f"--shard takes K/N with 1 <= K <= N, not {shard!r}")
    turns: dict[str, int] = {}
    selected, omitted = [], []
    for item in items:
        group = item.get_closest_marker("xdist_group")
        turn = turns.setdefault(group.args[0] if group else item.nodeid, len(turns))
        (selected if turn % int(parts) == int(part) - 1 else omitted).append(item)
    config.hook.pytest_deselected(items=omitted)
    items[:] = selected
