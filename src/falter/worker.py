"""Disposable processes for work that a hostile schema could make endless."""

import multiprocessing
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from multiprocessing.connection import Connection
from typing import Any

# How long a worker may take to start Python and import its libraries. This is the host's speed,
# not the schema's cost, so it is not charged to the caller's time limit.
STARTUP_SECONDS = 15.0


def ready(connection: Connection) -> None:
    """Called by a worker once its imports are done, before it looks at its input."""
    connection.send_bytes(b"ready")


@contextmanager
def disposable_worker(
    target: Callable[..., None], args: tuple[Any, ...]
) -> Iterator[Connection | None]:
    """Run `target(*args, connection)`, yield its connection once it is ready, then stop it.

    Yields None if the worker did not start in time. If it died, reading raises EOFError.
    """
    context = multiprocessing.get_context("spawn")
    receiver, sender = context.Pipe(duplex=False)
    process = context.Process(target=target, args=(*args, sender))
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
