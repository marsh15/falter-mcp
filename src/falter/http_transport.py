"""Bounded SDK streamable HTTP transport for explicitly trusted endpoints."""

import asyncio
import codecs
import json
import os
from collections.abc import AsyncIterator, Iterator
from contextlib import AsyncExitStack
from typing import Any, cast

import httpx2
from anyio import BrokenResourceError, ClosedResourceError
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import MCPError

from falter.errors import describe
from falter.models import TargetConfig
from falter.protocol import BudgetExceeded, TargetError
from falter.secret_observer import SecretObserver, redact_text
from falter.wire import summarize_results


def _response_messages(body: bytes, content_type: str) -> Iterator[str]:
    text = body.decode("utf-8", errors="replace")
    if content_type == "application/json":
        yield text
    elif content_type == "text/event-stream":
        lines = text.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
        data: list[str] = []
        event = "message"
        for line in lines.split("\n")[:-1]:
            if not line:
                if data and event in {"", "message"}:
                    yield "\n".join(data)
                data.clear()
                event = "message"
            else:
                field, _, value = line.partition(":")
                value = value.removeprefix(" ")
                if field == "data":
                    data.append(value)
                elif field == "event":
                    event = value


class _Stream(httpx2.AsyncByteStream):
    def __init__(
        self, inner: httpx2.AsyncByteStream, owner: "HttpSession", limit: int, capture: bytearray
    ):
        self.inner, self.owner, self.limit = inner, owner, limit
        self.size = 0
        self.capture = capture

    async def __aiter__(self) -> AsyncIterator[bytes]:
        try:
            async for chunk in self.inner:
                self.owner._observer.feed("stdout", chunk, stream=self)
                self.size += len(chunk)
                remaining = max(0, self.owner.target.budgets.capture_bytes - self.owner._bytes)
                self.capture.extend(chunk[:remaining])
                self.owner._bytes += len(chunk)
                if (
                    self.size > self.limit
                    or self.owner._bytes > self.owner.target.budgets.capture_bytes
                ):
                    exceeded = BudgetExceeded("HTTP response byte budget exceeded")
                    self.owner._fail(exceeded)
                    raise httpx2.StreamError(str(exceeded))
                yield chunk
        except httpx2.HTTPError as exc:
            # The endpoint broke off its reply. The SDK reports a stream error as one failed
            # request, but lets any other kind end the whole session as a task group error. It is
            # not ours to end either: the SDK's own listening stream may time out or be dropped.
            raise httpx2.StreamError(f"HTTP response failed: {exc}") from exc

    async def aclose(self) -> None:
        await self.inner.aclose()


class _BoundedTransport(httpx2.AsyncBaseTransport):
    def __init__(self, owner: "HttpSession"):
        self.owner = owner
        self.inner = httpx2.AsyncHTTPTransport(trust_env=False)

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        if request.url != httpx2.URL(str(self.owner.target.url)):
            self.owner._fail(TargetError("HTTP request URL differs from configured endpoint"))
            return httpx2.Response(403, request=request)
        if len(request.content) > self.owner.target.budgets.message_bytes:
            error: TargetError = BudgetExceeded("outgoing HTTP message byte budget exceeded")
            self.owner._fail(error)
            return httpx2.Response(403, request=request)
        if request.method == "POST":
            try:
                payload = json.loads(request.content)
            except (ValueError, UnicodeDecodeError):
                payload = None
            if isinstance(payload, dict) and "id" in payload:
                if self.owner._rpc_calls >= self.owner.target.budgets.rpc_calls:
                    self.owner._fail(BudgetExceeded("RPC call budget exceeded"))
                    return httpx2.Response(403, request=request)
                self.owner._rpc_calls += 1
                if payload.get("method") == "tools/call":
                    self.owner._tool_id = payload["id"]
        try:
            response = await self.inner.handle_async_request(request)
        except httpx2.HTTPError as exc:
            self.owner._fail(TargetError(self.owner._redact(f"HTTP request failed: {exc}")))
            return httpx2.Response(503, request=request)
        if 300 <= response.status_code < 400:
            await response.aclose()
            error = TargetError("HTTP redirects are not allowed")
            self.owner._fail(error)
            return httpx2.Response(403, request=request)
        if response.headers.get("content-encoding", "identity").lower() != "identity":
            await response.aclose()
            error = TargetError("compressed HTTP responses are not supported")
            self.owner._fail(error)
            return httpx2.Response(403, request=request)
        # The SDK separately bounds individual SSE events. The stream wrapper counts all
        # bytes, including SSE comments and heartbeats, before the SDK parses them.
        limit = self.owner.target.budgets.capture_bytes
        content_type = response.headers.get("content-type", "").partition(";")[0].strip().lower()
        if content_type != "text/event-stream":
            limit = self.owner.target.budgets.message_bytes
        capture = bytearray()
        response.stream = _Stream(
            cast(httpx2.AsyncByteStream, response.stream), self.owner, limit, capture
        )
        self.owner._responses.append(
            {"status": response.status_code, "body": capture, "content_type": content_type}
        )
        return response

    async def aclose(self) -> None:
        await self.inner.aclose()


class HttpSession:
    def __init__(self, target: TargetConfig, fixture: Any = None):
        self.target = target
        self._stack = AsyncExitStack()
        self._session: ClientSession | None = None
        self._failure: asyncio.Future[Exception] | None = None
        self._rpc_calls = 0
        self._bytes = 0
        self._responses: list[dict[str, Any]] = []
        self._secrets: list[str] = []
        self._observer = SecretObserver({})
        self._tool_id: Any = None

    @property
    def secret_events(self) -> list[dict[str, Any]]:
        return self._observer.events

    @property
    def rpc_calls(self) -> int:
        return self._rpc_calls

    @property
    def evidence(self) -> dict[str, Any]:
        return {
            "http_bytes": self._bytes,
            "responses": [
                {
                    "status": response["status"],
                    # The byte budget or the endpoint may have ended it anywhere, even inside a
                    # character. That one is left out: a replacement would hide a cut-off secret.
                    "body": redact_text(
                        codecs.getincrementaldecoder("utf-8")("replace").decode(response["body"]),
                        self._secrets,
                        cut=True,
                    ),
                }
                for response in self._responses
            ],
        }

    def _wire_messages(self, *, success_only: bool = True) -> Iterator[str]:
        for response in self._responses:
            if not success_only or 200 <= response["status"] < 300:
                yield from _response_messages(bytes(response["body"]), response["content_type"])

    @property
    def wire_results(self) -> list[dict[str, Any]]:
        return summarize_results(self._wire_messages())

    def _fail(self, error: Exception) -> None:
        if self._failure is not None and not self._failure.done():
            self._failure.set_result(error)

    def _redact(self, message: str) -> str:
        return redact_text(message, self._secrets)

    async def __aenter__(self) -> "HttpSession":
        missing = [name for name in self.target.headers.values() if name not in os.environ]
        if missing:
            raise TargetError(f"missing environment variable names: {', '.join(missing)}")
        headers = {name: os.environ[source] for name, source in self.target.headers.items()}
        self._observer = SecretObserver(
            {source: os.environ[source] for source in self.target.headers.values()}
        )
        self._secrets = sorted((v for v in headers.values() if v), key=len, reverse=True)
        headers["Accept-Encoding"] = "identity"
        self._failure = asyncio.get_running_loop().create_future()
        try:
            client = await self._stack.enter_async_context(
                httpx2.AsyncClient(
                    headers=headers,
                    trust_env=False,
                    follow_redirects=False,
                    transport=_BoundedTransport(self),
                    timeout=self.target.budgets.call_seconds,
                )
            )
            streams = await self._stack.enter_async_context(
                streamable_http_client(
                    str(self.target.url),
                    http_client=client,
                    max_sse_event_size=self.target.budgets.message_bytes,
                )
            )
            self._session = await self._stack.enter_async_context(ClientSession(*streams))
            return self
        except BaseException:
            await self._stack.aclose()
            raise

    async def _request(self, operation: Any, timeout: float) -> Any:
        if self._rpc_calls >= self.target.budgets.rpc_calls:
            operation.close()
            raise BudgetExceeded("RPC call budget exceeded")
        assert self._failure is not None
        task = asyncio.create_task(operation)
        try:
            done, _ = await asyncio.wait(
                {task, self._failure}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED
            )
            if self._failure in done:
                error = self._failure.result()
                raise type(error)(self._redact(str(error)))
            if task not in done:
                raise BudgetExceeded("target request deadline exceeded")
            try:
                return task.result()
            except Exception as exc:
                raise TargetError(self._redact(f"target request failed: {describe(exc)}")) from exc
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def initialize(self) -> dict[str, Any]:
        from falter.protocol import initialize_sdk

        assert self._session
        return await initialize_sdk(self._session, self.target, self._request)

    async def list_tools(self) -> list[dict[str, Any]]:
        from falter.protocol import list_tools_sdk

        assert self._session
        return await list_tools_sdk(self._session, self.target, self._request)

    def _verify_tool_error(self, exc: Exception) -> dict[str, Any] | None:
        cause = exc.__cause__
        if not isinstance(cause, MCPError) or self._tool_id is None:
            return None
        for candidate in self._wire_messages(success_only=False):
            try:
                message = json.loads(candidate)
            except (ValueError, RecursionError):
                continue
            if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
                continue
            error = message.get("error")
            if (
                type(message.get("id")) is type(self._tool_id)
                and message.get("id") == self._tool_id
                and isinstance(error, dict)
                and error.get("code") == cause.code
                and error.get("message") == cause.message
            ):
                return error
        return None

    async def call_tool(
        self, name: str, args: dict[str, Any], continuations: list[dict[str, Any]] | None = None
    ) -> dict[str, Any]:
        from falter.protocol import call_tool_sdk

        assert self._session
        self._tool_id = None
        return await call_tool_sdk(
            self._session,
            self.target,
            self._request,
            name,
            args,
            self._verify_tool_error,
            continuations,
        )

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        try:
            await self._stack.aclose()
        except BaseExceptionGroup as group:
            # Session teardown closes the receiving channel before the HTTP task
            # group is stopped. A final SDK error delivery may race that closure.
            _, remaining = group.split((ClosedResourceError, BrokenResourceError))
            if remaining is None:
                return
            expected, other = remaining.split(TargetError)
            if (
                other is not None
                or expected is None
                or self._failure is None
                or not self._failure.done()
            ):
                raise
