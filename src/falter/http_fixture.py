"""Local HTTP fixture with fixed responses and bounded request observation."""

import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from falter.models import HttpFixtureConfig


class FixtureError(Exception):
    """The fixture could not safely observe a request."""


class ControlledHttpFixture:
    def __init__(
        self, config: HttpFixtureConfig, max_body_bytes: int = 2_097_152, max_requests: int = 200
    ) -> None:
        if max_body_bytes < 0 or max_requests <= 0:
            raise ValueError("invalid HTTP fixture limits")
        self._routes = {(route.method, route.path): route for route in config.routes}
        self._max_body_bytes = max_body_bytes
        self._max_requests = max_requests
        self._requests: list[dict[str, str]] = []
        self._error: str | None = None
        self._lock = threading.Lock()
        self._condition = threading.Condition(self._lock)
        self._finish_lock = threading.Lock()
        self._connections: set[Any] = set()
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.url: str

    def __enter__(self) -> "ControlledHttpFixture":
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            def setup(self) -> None:
                super().setup()
                self.connection.settimeout(2)

            def log_message(self, format: str, *args: Any) -> None:
                pass

            def send_error(self, code: int, *args: Any, **kwargs: Any) -> None:
                # The base class calls this for requests it refuses by itself, such as one with
                # an unlisted method. Those must not look as if nothing was sent.
                with fixture._lock:
                    if fixture._error is None:
                        fixture._error = f"request refused by the fixture with status {int(code)}"
                super().send_error(code, *args, **kwargs)

            def handle_request(self) -> None:
                try:
                    if self.headers.get("Transfer-Encoding"):
                        raise FixtureError("transfer encoding is unsupported")
                    length_text = self.headers.get("Content-Length", "0")
                    if not length_text.isdecimal():
                        raise FixtureError("invalid request content length")
                    length = int(length_text)
                    if length > fixture._max_body_bytes:
                        raise FixtureError("request body exceeds fixture budget")
                    body_bytes = self.rfile.read(length)
                    if len(body_bytes) != length:
                        raise FixtureError("incomplete request body")
                    body = body_bytes.decode("utf-8")
                    with fixture._lock:
                        if len(fixture._requests) >= fixture._max_requests:
                            raise FixtureError("request count exceeds fixture budget")
                        fixture._requests.append(
                            {"method": self.command, "path": self.path, "body": body}
                        )
                    route = fixture._routes.get((self.command, self.path))
                    payload = route.body.encode("utf-8") if route else b""
                    self.send_response(route.status if route else 404)
                    if route:
                        for name, value in route.headers.items():
                            self.send_header(name, value)
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    if self.command != "HEAD":
                        self.wfile.write(payload)
                except (FixtureError, UnicodeDecodeError, TimeoutError) as exc:
                    with fixture._lock:
                        fixture._error = str(exc)
                    try:
                        self.send_error(400)
                    except OSError:
                        pass

            do_GET = handle_request
            do_POST = handle_request
            do_PUT = handle_request
            do_PATCH = handle_request
            do_DELETE = handle_request
            do_HEAD = handle_request
            do_OPTIONS = handle_request

        class BoundedServer(ThreadingHTTPServer):
            daemon_threads = True
            _slots = threading.BoundedSemaphore(32)

            def process_request(self, request: Any, client_address: Any) -> None:
                if not self._slots.acquire(blocking=False):
                    with fixture._lock:
                        fixture._error = "concurrent request limit exceeded"
                    self.shutdown_request(request)
                    return
                try:
                    with fixture._condition:
                        fixture._connections.add(request)
                    super().process_request(request, client_address)
                except BaseException:
                    with fixture._condition:
                        fixture._connections.discard(request)
                        fixture._condition.notify_all()
                    self._slots.release()
                    raise

            def process_request_thread(self, request: Any, client_address: Any) -> None:
                try:
                    super().process_request_thread(request, client_address)
                finally:
                    with fixture._condition:
                        fixture._connections.discard(request)
                        fixture._condition.notify_all()
                    self._slots.release()

        if self._server is not None:
            raise RuntimeError("HTTP fixture is already active")
        self._server = BoundedServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self._server.server_port}"
        self._thread = threading.Thread(
            target=self._server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        self._thread.start()
        return self

    def observe(self) -> list[dict[str, str]]:
        with self._lock:
            if self._error:
                raise FixtureError(self._error)
            return [dict(request) for request in self._requests]

    def finish(self, timeout: float = 2.1) -> None:
        """Stop admission and bound completion of accepted requests before observing."""
        deadline = time.monotonic() + max(0, timeout)
        with self._finish_lock:
            self._finish(deadline)

    def _finish(self, deadline: float) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            if self._thread is not None:
                self._thread.join(timeout=max(0, deadline - time.monotonic()))
            self._server = None
            self._thread = None
        with self._condition:
            while self._connections:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self._error = "HTTP fixture requests did not finish before observation deadline"
                    for connection in self._connections:
                        try:
                            connection.shutdown(socket.SHUT_RDWR)
                        except OSError:
                            pass
                    raise FixtureError(self._error)
                self._condition.wait(remaining)

    def __exit__(self, exc_type: object, exc_value: object, traceback: object) -> None:
        self.finish()
