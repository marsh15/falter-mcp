"""Run one CI partition, keeping tests that share a server scan on the same runner."""

import sys

import pytest

AUTO_SHARDS = ("auto-1", "auto-2", "auto-3")


class Partition:
    def __init__(self, name):
        self.name = name

    @pytest.hookimpl(trylast=True)
    def pytest_collection_modifyitems(self, config, items):
        selected, omitted = [], []
        index = 0
        for item in items:
            if item.get_closest_marker("docker"):
                group = "docker"
            elif item.path.name != "test_auto.py":
                group = "other"
            elif "clean_scan" in item.fixturenames:
                group = AUTO_SHARDS[0]
            else:
                group = AUTO_SHARDS[index % len(AUTO_SHARDS)]
                index += 1
            (selected if group == self.name else omitted).append(item)
        config.hook.pytest_deselected(items=omitted)
        items[:] = selected


if __name__ == "__main__":
    raise SystemExit(
        pytest.main(["-m", "reference", *sys.argv[2:]], plugins=[Partition(sys.argv[1])])
    )
