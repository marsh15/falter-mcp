import os
import subprocess
import sys
import threading
import time
from multiprocessing import forkserver, get_all_start_methods

import pytest

from falter import worker
from falter.models import Outcome
from falter.schema import inspect_schema

pytestmark = pytest.mark.skipif(
    "forkserver" not in get_all_start_methods(), reason="no forkserver on this platform"
)

# Prints how workers are started and what one decides, from a fresh process.
INSPECT = """
from falter import worker
from falter.schema import inspect_schema

if __name__ == "__main__":
    print(worker._context().get_start_method())
    print(inspect_schema({"type": "object"}, timeout_seconds=30).outcome)
"""


def test_workers_are_forked_from_a_server_and_never_import_from_the_working_directory(tmp_path):
    script = tmp_path / "script" / "inspect_once.py"
    script.parent.mkdir()
    script.write_text(INSPECT)
    # A scanned repository can hold anything, including modules the worker server imports.
    scanned = tmp_path / "scanned"
    scanned.mkdir()
    for name in ("socket", "selectors", "array", "jsonschema"):
        (scanned / f"{name}.py").write_text(
            f"open('imported-{name}', 'w').close()\nraise OSError\n"
        )

    done = subprocess.run(
        [sys.executable, str(script)],
        cwd=scanned,
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )

    assert done.returncode == 0, done.stderr
    assert done.stdout.split() == ["forkserver", "pass"]
    assert list(scanned.glob("imported-*")) == []


def test_each_job_gets_its_own_worker_process():
    pids = []
    for _ in range(2):
        with worker.disposable_worker(_report_pid, ()) as receiver:
            assert receiver is not None
            pids.append(receiver.recv())
    assert pids[0] != pids[1]


def _report_pid(connection):
    worker.ready(connection)
    connection.send(os.getpid())


@pytest.mark.parametrize("previous", [None, "0"])
def test_the_safe_path_setting_is_only_for_the_worker_server(monkeypatch, previous):
    if previous is None:
        monkeypatch.delenv("PYTHONSAFEPATH", raising=False)
    else:
        monkeypatch.setenv("PYTHONSAFEPATH", previous)
    seen = []
    monkeypatch.setattr(
        forkserver, "ensure_running", lambda: seen.append(os.environ["PYTHONSAFEPATH"])
    )

    worker._context()

    assert seen == ["1"] and os.environ.get("PYTHONSAFEPATH") == previous


def test_checks_starting_together_leave_the_safe_path_setting_as_it_was(monkeypatch):
    # A check that ran out of time still runs in its thread while the next one starts.
    monkeypatch.delenv("PYTHONSAFEPATH", raising=False)
    monkeypatch.setattr(forkserver, "ensure_running", lambda: time.sleep(0.1))
    first, second = (threading.Thread(target=worker._context) for _ in range(2))

    first.start()
    time.sleep(0.05)
    second.start()
    first.join()
    second.join()

    assert "PYTHONSAFEPATH" not in os.environ


def test_each_worker_starts_its_own_interpreter_when_the_server_cannot_run(monkeypatch):
    def refuse():
        raise OSError("AF_UNIX path too long")

    monkeypatch.setattr(forkserver, "ensure_running", refuse)

    assert worker._context().get_start_method() == "spawn"
    assert inspect_schema({"type": "object"}, timeout_seconds=30).outcome == Outcome.PASS
