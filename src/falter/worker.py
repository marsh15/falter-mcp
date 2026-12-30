"""Disposable processes for work that a hostile schema could make endless."""

import multiprocessing
import os
import sys
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from multiprocessing.connection import Connection
from multiprocessing.context import BaseContext
from typing import Any

# How long a worker may take to start Python and import its libraries. This is the host's speed,
# not the schema's cost, so it is not charged to the caller's time limit.
STARTUP_SECONDS = 15.0

# Imported once by the server that workers are forked from. Workers also import the program's
# main script, which for the CLI is `falter.cli`.
PRELOAD = ("falter.schema", "falter.generation", "falter.cli")

# Checks run in threads, and starting the server changes an environment variable for a moment.
_starting = threading.Lock()


def ready(connection: Connection) -> None:
    """Called by a worker once its imports are done, before it looks at its input."""
    connection.send_bytes(b"ready")


def _context() -> BaseContext:
    """Each worker is forked from a clean server that has its imports done but has never seen
    input, so it is as disposable as a new interpreter and much cheaper to start. Where that
    server cannot run, each worker starts its own interpreter.
    """
    # With -E or -I the server would ignore PYTHONSAFEPATH, set below.
    if "forkserver" not in multiprocessing.get_all_start_methods() or sys.flags.ignore_environment:
        return multiprocessing.get_context("spawn")
    from multiprocessing import forkserver

    context = multiprocessing.get_context("forkserver")
    context.set_forkserver_preload(list(PRELOAD))
    # The server is started with `python -c`, which would import from the working directory,
    # and that may be the repository of the server under test.
    with _starting:
        previous = os.environ.get("PYTHONSAFEPATH")
        os.environ["PYTHONSAFEPATH"] = "1"
        try:
            forkserver.ensure_running()
        except OSError:  # For example a temporary directory too long for a Unix socket.
            return multiprocessing.get_context("spawn")
        finally:
            if previous is None:
                del os.environ["PYTHONSAFEPATH"]
            else:
                os.environ["PYTHONSAFEPATH"] = previous
    return context


@contextmanager
def disposable_worker(
    target: Callable[..., None], args: tuple[Any, ...]
) -> Iterator[Connection | None]:
    """Run `target(*args, connection)`, yield its connection once it is ready, then stop it.

    Yields None if the worker did not start in time. If it died, reading raises EOFError.
    """
    context = _context()
    receiver, sender = context.Pipe(duplex=False)
    process = context.Process(target=target, args=(*args, sender))  # type: ignore[attr-defined]
    try:
        process.start()
        sender.close()
        started = receiver.poll(STARTUP_SECONDS)
        if started:
            try:
                receiver.recv_bytes()
            except EOFError:
                pass  # The caller's own read reports it.
        yield receiver if started else None
    finally:
        sender.close()
        receiver.close()
        if process.pid is not None:
            if process.is_alive():
                process.terminate()
                process.join(0.2)
            if process.is_alive():
                process.kill()
            process.join(0.2)
