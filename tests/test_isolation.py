import os
import platform
import subprocess
import uuid

import pytest

from falter.isolation import restricted_container_args

IMAGE = "example/python@sha256:" + "a" * 64


def test_restricted_specification_is_fixed(monkeypatch):
    monkeypatch.setattr("falter.isolation.platform.system", lambda: "Linux")
    args = restricted_container_args(
        IMAGE, ["python", "-c", "literal; $(touch sentinel)"], disposable_worker=True, name="test"
    )
    assert args[args.index("--network") + 1] == "none"
    assert "--pull=never" in args
    assert args[args.index("--memory-swap") + 1] == "512m"
    for flag in [
        "--read-only",
        "--cap-drop",
        "--security-opt",
        "--user",
        "--memory",
        "--cpus",
        "--pids-limit",
        "--tmpfs",
    ]:
        assert flag in args
    scratch = args[args.index("--tmpfs") + 1]
    assert "uid=65532,gid=65532,mode=0700" in scratch
    assert "--privileged" not in args and "--mount" not in args and "--volume" not in args
    assert args[-1] == "literal; $(touch sentinel)"


@pytest.mark.parametrize(
    "image", ["python:latest", "python@sha256:abc", "-flag@sha256:" + "a" * 64]
)
def test_requires_digest(monkeypatch, image):
    monkeypatch.setattr("falter.isolation.platform.system", lambda: "Linux")
    with pytest.raises(ValueError):
        restricted_container_args(image, ["python"], disposable_worker=True, name="test")


def test_requires_worker_and_valid_argv(monkeypatch):
    monkeypatch.setattr("falter.isolation.platform.system", lambda: "Linux")
    for kwargs in [
        dict(disposable_worker=False, name="ok"),
        dict(disposable_worker=True, name="bad/name"),
    ]:
        with pytest.raises(ValueError):
            restricted_container_args(IMAGE, ["python"], **kwargs)
    with pytest.raises(ValueError):
        restricted_container_args(IMAGE, [], disposable_worker=True, name="ok")
    monkeypatch.setattr("falter.isolation.platform.system", lambda: "Darwin")
    with pytest.raises(ValueError):
        restricted_container_args(IMAGE, ["python"], disposable_worker=True, name="ok")


@pytest.mark.worker_safety
def test_disposable_linux_worker_controls():
    if platform.system() != "Linux" or os.environ.get("FALTER_DISPOSABLE_WORKER") != "1":
        pytest.skip("requires an explicitly enabled disposable Linux worker")
    image = os.environ.get("FALTER_WORKER_IMAGE")
    if not image:
        pytest.fail("FALTER_WORKER_IMAGE must be an approved pinned image")
    name = "falter-acceptance-" + uuid.uuid4().hex
    code = """import os, pathlib
assert os.getuid() == 65532
assert os.environ.get("HOST_SYNTHETIC_SECRET") is None
assert os.environ["FALTER_SYNTHETIC"] == "fixture"
assert set(os.listdir("/sys/class/net")) == {"lo"}
assert int(pathlib.Path("/sys/fs/cgroup/memory.max").read_text().strip()) <= 536870912
assert int(pathlib.Path("/sys/fs/cgroup/pids.max").read_text().strip()) <= 128
lines = pathlib.Path("/proc/self/status").read_text().splitlines()
assert int(next(line.split()[1] for line in lines if line.startswith("CapEff:")), 16) == 0
assert next(line.split()[1] for line in lines if line.startswith("NoNewPrivs:")) == "1"
quota, period = pathlib.Path("/sys/fs/cgroup/cpu.max").read_text().split()
assert quota != "max" and int(quota) <= int(period)
mount = next(line.split() for line in pathlib.Path("/proc/mounts").read_text().splitlines()
             if line.split()[1] == "/work")
assert mount[2] == "tmpfs" and {"nodev", "nosuid"} <= set(mount[3].split(","))
fs = os.statvfs("/work")
assert fs.f_frsize * fs.f_blocks <= 256 * 1024 * 1024
pathlib.Path("/work/probe").write_text("ok")
try:
    pathlib.Path("/probe").write_text("denied")
except OSError:
    pass
else:
    raise AssertionError("root filesystem writable")
"""
    args = restricted_container_args(
        image, ["python", "-c", code], disposable_worker=True, name=name
    )
    try:
        result = subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
            env={**os.environ, "HOST_SYNTHETIC_SECRET": "sentinel"},
        )
        assert result.returncode == 0, result.stderr
    finally:
        removed = subprocess.run(
            ["docker", "rm", "--force", name], capture_output=True, timeout=15, check=False
        )
        assert removed.returncode == 0, removed.stderr.decode(errors="replace")
        inspected = subprocess.run(
            ["docker", "inspect", name], capture_output=True, timeout=15, check=False
        )
        assert inspected.returncode != 0, "fixture container remained after cleanup"
