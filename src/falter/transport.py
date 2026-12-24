"""Bounded native stdio transport for trusted, maintainer-owned targets.

Native execution is not a sandbox. The target has the invoking user's OS privileges.
"""

import asyncio
import codecs
import json
import os
import signal
from collections.abc import Coroutine
from contextlib import suppress
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import anyio
import mcp_types as types
from mcp import ClientSession

# This stream is from the same pinned SDK as the protocol operations.
from mcp.shared._context_streams import ContextReceiveStream, create_context_streams
from mcp.shared.dispatcher import as_request_id
from mcp.shared.exceptions import MCPError
from mcp.shared.message import SessionMessage
from pydantic import TypeAdapter

from falter.errors import RequestDeadlineExceeded, describe
from falter.models import TargetConfig
from falter.protocol import (
    BudgetExceeded as BudgetExceeded,
)
from falter.protocol import (
    TargetError as TargetError,
)
from falter.protocol import (
    call_tool_sdk,
    initialize_sdk,
    list_tools_sdk,
)
from falter.secret_observer import SecretObserver, redact_text
from falter.wire import summarize_results

MAX_NOISE_LINES = 20
MAX_NOISE_CHARS = 256
# How long a server gets to exit by itself after its input is closed, before it is signalled.
STDIN_CLOSE_GRACE = 2.0
# How long the kernel gets to report a process gone after SIGKILL.
KILL_SECONDS = 5.0
# A request no server implements, to see how a server answers one (P005).
UNKNOWN_METHOD = "falter/unknown-method"
UNKNOWN_METHOD_ID = "falter-p005"
_MESSAGE_ADAPTER: TypeAdapter[Any] = TypeAdapter(cast(Any, types.JSONRPCMessage))


async def finish_despite_cancel[T](cleanup: Coroutine[Any, Any, T]) -> T:
    """Run a bounded cleanup to its end, then let any cancellation that arrived through.

    A deadline that expires during cleanup would otherwise stop it halfway and leave a server
    process or container running.
    """
    task = asyncio.create_task(cleanup)
    cancelled: asyncio.CancelledError | None = None
    while not task.done():
        try:
            await asyncio.wait({task})
        except asyncio.CancelledError as exc:
            cancelled = exc
    if cancelled is not None:
        if not task.cancelled():
            task.exception()  # Mark it retrieved; the cancellation takes precedence.
        raise cancelled
    return task.result()


@dataclass
class _ToolCall:
    request_id: types.RequestId | None = None
    error: dict[str, Any] | None = None

    def verified_error(self, exc: Exception) -> dict[str, Any] | None:
        cause = exc.__cause__
        if (
            isinstance(cause, MCPError)
            and self.error is not None
            and self.error.get("code") == cause.code
            and self.error.get("message") == cause.message
            and self.error.get("data") == cause.data
        ):
            return self.error
        return None


_TOOL_CALL: ContextVar[_ToolCall | None] = ContextVar("falter_tool_call", default=None)


class NativeSession:
    """Run a target with an explicit environment and a bounded SDK stream bridge."""

    def __init__(
        self,
        target: TargetConfig,
        fixture: Path,
        *,
        tolerate_stdout_noise: bool = False,
        synthetic_env: dict[str, str] | None = None,
        watch_env: dict[str, str] | None = None,
        launcher_env: dict[str, str] | None = None,
    ):
        self.target = target
        # Made-up values Falter plants in the child's environment and then watches for.
        self._synthetic_env = dict(synthetic_env or {})
        # Made-up values planted somewhere else (inside a container): watched, not injected.
        self._watch_env = dict(watch_env or {})
        # Variables the launching program itself needs, such as a container client's PATH.
        self._launcher_env = dict(launcher_env or {})
        self._tolerate_noise = tolerate_stdout_noise
        self._noise: list[str] = []
        # Set when the SDK refused a tool listing that the server did send.
        self.listing_refused: str | None = None
        self.fixture = fixture.resolve()
        self._evidence: dict[str, Any] = {
            "stdout_bytes": 0,
            "stderr_bytes": 0,
            "messages": [],
            "stderr": "",
        }
        # Chunks can end inside a character, so stderr is decoded across them.
        self._stderr_text = codecs.getincrementaldecoder("utf-8")("replace")
        self._secrets: list[str] = []
        self._observer = SecretObserver({})
        self._rpc_calls = 0
        self._tool_calls: dict[types.RequestId, _ToolCall] = {}
        self._process: asyncio.subprocess.Process | None = None
        self._tasks: list[asyncio.Task[Any]] = []
        self._session: ClientSession | None = None
        self._failure: asyncio.Future[Exception] | None = None
        self._observation_failure: Exception | None = None
        self._delivered_observation_failure: Exception | None = None
        self._closing = False
        # Whether the server exited by itself once its input closed; None when not observed.
        self.shutdown: dict[str, Any] | None = None
        # The `_meta` the SDK put on its latest request (the modern revision requires one).
        self._request_meta: Any = None

    def _redact(self, value: str) -> str:
        return redact_text(value, self._secrets)

    @property
    def secret_events(self) -> list[dict[str, Any]]:
        return self._observer.events

    @property
    def rpc_calls(self) -> int:
        """Number of outbound RPC requests attempted by this session."""
        return self._rpc_calls

    @property
    def evidence(self) -> dict[str, Any]:
        return {
            **self._evidence,
            # The byte budget or the end of the process may have cut it anywhere.
            "stderr": redact_text(self._evidence["stderr"], self._secrets, cut=True),
            "messages": [self._redact(message) for message in self._evidence["messages"]],
        }

    @property
    def wire_results(self) -> list[dict[str, Any]]:
        return summarize_results(self._evidence["messages"])

    async def __aenter__(self) -> "NativeSession":
        command = self.target.command
        if not Path(command[0]).is_absolute():
            raise TargetError("target command must be an absolute executable path")
        if "FALTER_FIXTURE" in self.target.env:
            raise TargetError("FALTER_FIXTURE is reserved")
        missing = [source for source in self.target.env.values() if source not in os.environ]
        if missing:
            raise TargetError(f"missing environment variable names: {', '.join(missing)}")
        if self._synthetic_env.keys() & self.target.env.keys():
            raise TargetError("a synthetic credential collides with a mapped environment variable")
        child_env = {**self._launcher_env}
        child_env.update({name: os.environ[source] for name, source in self.target.env.items()})
        child_env.update(self._synthetic_env)
        watched = {**self._synthetic_env, **self._watch_env}
        self._observer = SecretObserver(
            {
                **{source: os.environ[source] for source in self.target.env.values()},
                **{f"synthetic:{name}": value for name, value in watched.items()},
            }
        )
        mapped = {name: os.environ[source] for name, source in self.target.env.items()}
        self._secrets = sorted(
            (value for value in {**mapped, **watched}.values() if value), key=len, reverse=True
        )
        self._failure = asyncio.get_running_loop().create_future()
        try:
            async with asyncio.timeout(self.target.budgets.startup_seconds):
                self._process = await asyncio.create_subprocess_exec(
                    *command,
                    cwd=self.fixture,
                    env={**child_env, "FALTER_FIXTURE": str(self.fixture)},
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    start_new_session=True,
                )
                incoming, read = anyio.create_memory_object_stream[SessionMessage | Exception](0)
                write, outgoing = create_context_streams[SessionMessage](0)
                self._tasks = [
                    asyncio.create_task(self._read_stdout(incoming)),
                    asyncio.create_task(self._read_stderr()),
                    asyncio.create_task(self._write_stdin(outgoing)),
                ]
                self._session = ClientSession(read, write)
                await self._session.__aenter__()
            return self
        except TimeoutError as exc:
            await self._cleanup()
            raise BudgetExceeded("target startup deadline exceeded") from exc
        except OSError as exc:
            await self._cleanup()
            raise TargetError(self._redact(f"target startup failed: {describe(exc)}")) from exc
        except BaseException:
            await self._cleanup()
            raise

    def _fail(self, error: Exception, *, observation: bool = False) -> None:
        if observation and self._observation_failure is None:
            self._observation_failure = error
        if self._failure is not None and not self._failure.done():
            self._failure.set_result(error)

    def _capture(self, kind: str, data: bytes) -> None:
        self._observer.feed(kind, data)
        key = f"{kind}_bytes"
        self._evidence[key] += len(data)
        if (
            self._evidence["stdout_bytes"] + self._evidence["stderr_bytes"]
            > self.target.budgets.capture_bytes
        ):
            raise BudgetExceeded("combined stdout and stderr capture budget exceeded")
        if kind == "stderr":
            self._evidence["stderr"] += self._stderr_text.decode(data)

    def _note_noise(self, line: bytes | bytearray) -> None:
        # Keep only a short sample; the point is to show what was written, not to archive it.
        if len(self._noise) < MAX_NOISE_LINES:
            # Redacted first: cutting could leave part of a secret that no longer matches.
            text = self._redact(line.decode("utf-8", errors="replace"))
            self._noise.append(text[:MAX_NOISE_CHARS])

    @property
    def stdout_noise(self) -> list[str]:
        """Lines the server wrote to stdout that were not protocol messages."""
        return list(self._noise)

    @staticmethod
    def _is_probe_reply(line: bytes | bytearray) -> bool:
        if UNKNOWN_METHOD_ID.encode() not in line:
            return False
        try:
            parsed = json.loads(line)
        except (ValueError, RecursionError):
            return False
        return isinstance(parsed, dict) and parsed.get("id") == UNKNOWN_METHOD_ID

    async def _read_stdout(self, incoming: Any) -> None:
        assert self._process and self._process.stdout
        pending = bytearray()
        try:
            async with incoming:
                while chunk := await self._process.stdout.read(65536):
                    self._capture("stdout", chunk)
                    pending.extend(chunk)
                    # One split per chunk keeps this linear, whatever the server writes: nothing
                    # else runs here, deadlines included, until the chunk has been handled.
                    *lines, pending = pending.split(b"\n")
                    for line in lines:
                        if len(line) > self.target.budgets.message_bytes:
                            raise BudgetExceeded("protocol message byte budget exceeded")
                        if self._tolerate_noise and not line.lstrip().startswith(b"{"):
                            self._note_noise(line)
                            continue
                        if self._is_probe_reply(line):
                            # The SDK did not send this request, and it would end the session
                            # over a malformed reply, which is what the probe looks for.
                            self._evidence["messages"].append(line.decode("utf-8", "replace"))
                            continue
                        message = _MESSAGE_ADAPTER.validate_json(line)
                        parsed = json.loads(line)
                        if isinstance(message, types.JSONRPCError):
                            error_id = as_request_id(parsed.get("id"))
                            call = self._tool_calls.get(error_id) if error_id is not None else None
                            if call is not None and call.error is None:
                                call.error = parsed["error"]
                        self._evidence["messages"].append(line.decode("utf-8", errors="replace"))
                        try:
                            await incoming.send(SessionMessage(message))
                        except (anyio.BrokenResourceError, anyio.ClosedResourceError):
                            if not self._closing:
                                raise
                    if len(pending) > self.target.budgets.message_bytes:
                        raise BudgetExceeded("protocol message byte budget exceeded")
                self._fail(TargetError("target stdout closed"))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._fail(
                exc
                if isinstance(exc, TargetError)
                else TargetError(f"invalid target stdout: {describe(exc)}"),
                observation=True,
            )

    async def _read_stderr(self) -> None:
        assert self._process and self._process.stderr
        try:
            while chunk := await self._process.stderr.read(65536):
                self._capture("stderr", chunk)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._fail(
                exc if isinstance(exc, TargetError) else TargetError(f"stderr read failed: {exc}"),
                observation=True,
            )

    async def _write_stdin(self, outgoing: ContextReceiveStream[SessionMessage]) -> None:
        assert self._process and self._process.stdin
        try:
            async with outgoing:
                async for item in outgoing:
                    data = (
                        item.message.model_dump_json(by_alias=True, exclude_unset=True).encode()
                        + b"\n"
                    )
                    if len(data) - 1 > self.target.budgets.message_bytes:
                        raise BudgetExceeded("outgoing protocol message byte budget exceeded")
                    parsed = json.loads(data)
                    if "id" in parsed and "method" in parsed:
                        if self._rpc_calls >= self.target.budgets.rpc_calls:
                            raise BudgetExceeded("RPC call budget exceeded")
                        self._rpc_calls += 1
                    if "id" in parsed and isinstance(parsed.get("params"), dict):
                        self._request_meta = parsed["params"].get("_meta")
                    if parsed.get("method") == "tools/call":
                        context = outgoing.last_context
                        call = context.get(_TOOL_CALL) if context is not None else None
                        if call is not None:
                            if call.request_id is not None:
                                self._tool_calls.pop(call.request_id, None)
                            call.request_id = as_request_id(parsed.get("id"))
                            call.error = None
                            if call.request_id is not None:
                                self._tool_calls[call.request_id] = call
                    self._process.stdin.write(data)
                    await self._process.stdin.drain()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._fail(
                exc if isinstance(exc, TargetError) else TargetError(f"stdin write failed: {exc}"),
                observation=True,
            )

    async def _request(self, operation: Any, timeout: float) -> Any:
        if self._rpc_calls >= self.target.budgets.rpc_calls:
            operation.close()
            raise BudgetExceeded("RPC call budget exceeded")
        assert self._failure
        task = asyncio.create_task(operation)
        try:
            done, _ = await asyncio.wait(
                {task, self._failure}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED
            )
            answered = task in done and not task.cancelled() and task.exception() is None
            # A reply that arrived together with the end of the stream still counts as a reply.
            if self._failure in done and not (answered and self._observation_failure is None):
                error = self._failure.result()
                if error is self._observation_failure:
                    self._delivered_observation_failure = error
                raise type(error)(self._redact(str(error)))
            if task not in done:
                raise RequestDeadlineExceeded("target request deadline exceeded")
            try:
                return task.result()
            except Exception as exc:
                raise TargetError(self._redact(f"target request failed: {describe(exc)}")) from exc
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    @property
    def exit_code(self) -> int | None:
        """The server process's exit status, or None while it is still running."""
        return self._process.returncode if self._process else None

    async def wait_exit(self, timeout: float = 1.0) -> int | None:
        """Give a server that just stopped answering a moment to report its exit status."""
        if self._process is None:
            return None
        try:
            await asyncio.wait_for(self._process.wait(), timeout)
        except TimeoutError:
            pass
        return self._process.returncode

    async def probe_unknown_method(self, timeout: float = 2.0) -> dict[str, Any] | None:
        """Send a request for a method no server has and return the raw reply, or None.

        The SDK client cannot send a method it does not know, so the line is written to the
        server directly and the reply is picked out of the recorded messages by its id.
        """
        process = self._process
        if process is None or process.returncode is not None or process.stdin is None:
            return None
        if self._rpc_calls >= self.target.budgets.rpc_calls:
            raise BudgetExceeded("RPC call budget exceeded")
        seen = len(self._evidence["messages"])
        request: dict[str, Any] = {
            "jsonrpc": "2.0",
            "id": UNKNOWN_METHOD_ID,
            "method": UNKNOWN_METHOD,
        }
        if self._request_meta is not None:
            # Whatever envelope this revision wants on every request, copied from the SDK's own.
            request["params"] = {"_meta": self._request_meta}
        data = json.dumps(request).encode()
        if len(data) > self.target.budgets.message_bytes:
            raise BudgetExceeded("outgoing protocol message byte budget exceeded")
        self._rpc_calls += 1
        try:
            process.stdin.write(data + b"\n")
            await process.stdin.drain()
        except OSError:
            return None
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while loop.time() < deadline:
            for line in self._evidence["messages"][seen:]:
                try:
                    parsed = json.loads(line)
                except ValueError:
                    continue
                if isinstance(parsed, dict) and parsed.get("id") == UNKNOWN_METHOD_ID:
                    return parsed
            await asyncio.sleep(0.02)
        return None

    async def responsive(self, timeout: float = 2.0) -> bool:
        """True when the process is alive and answers a tool listing within `timeout`."""
        if self._process is None or self._process.returncode is not None or not self._session:
            return False
        seen = len(self._evidence["messages"])
        try:
            await self._request(self._session.list_tools(), timeout)
        except RequestDeadlineExceeded:
            return False
        except BudgetExceeded:
            raise
        except TargetError:
            # An error, or a reply the SDK refuses to parse, is still a reply: the server is
            # alive. Only a missing answer, a closed stream or a timeout means it is not.
            closed = self._failure is None or self._failure.done()
            return not closed and self._answered_since(seen)
        return True

    def _answered_since(self, seen: int) -> bool:
        for message in self._evidence["messages"][seen:]:
            parsed = json.loads(message)
            if "id" in parsed and "method" not in parsed:
                return True
        return False

    async def initialize(self) -> dict[str, Any]:
        assert self._session
        return await initialize_sdk(self._session, self.target, self._request)

    async def list_tools(self) -> list[dict[str, Any]]:
        assert self._session
        seen = len(self._evidence["messages"])
        try:
            return await list_tools_sdk(self._session, self.target, self._request)
        except TargetError as exc:
            raw = self._refused_listing(seen) if "validation error" in str(exc) else None
            if raw is None:
                raise
            # The SDK refused a reply the server did send. Falter must still be able to look
            # at it, so use the raw reply it captured and remember that the SDK objected.
            self.listing_refused = str(exc).splitlines()[0][:300]
        tools, cursor = raw
        followed: set[str] = set()
        # The SDK stopped at the page it refused. The tools on later pages count as well.
        while cursor is not None:
            if not isinstance(cursor, str) or cursor in followed:
                raise TargetError("target repeated or malformed a pagination cursor")
            followed.add(cursor)
            page = len(self._evidence["messages"])
            params = types.PaginatedRequestParams(cursor=cursor)
            try:
                await self._request(
                    self._session.list_tools(params=params), self.target.budgets.call_seconds
                )
            except TargetError as exc:
                if "validation error" not in str(exc):
                    raise
            raw = self._refused_listing(page)
            if raw is None:
                raise TargetError("a later page of the tool listing is unusable")
            tools, cursor = [*tools, *raw[0]], raw[1]
        return tools

    def _refused_listing(self, seen: int) -> tuple[list[dict[str, Any]], Any] | None:
        """The tools of every raw tools/list page since `seen`, and the last page's cursor.

        A tool without a name can be neither called nor reported on, so it makes the listing
        unusable, as it does for the SDK.
        """
        listed: list[dict[str, Any]] | None = None
        cursor = None
        for message in self._evidence["messages"][seen:]:
            try:
                result = json.loads(message).get("result")
            except (ValueError, AttributeError):
                continue
            tools = result.get("tools") if isinstance(result, dict) else None
            if not isinstance(tools, list):
                continue
            if not all(isinstance(t, dict) and isinstance(t.get("name"), str) for t in tools):
                return None
            listed = [*(listed or []), *tools]
            cursor = result.get("nextCursor")
        return None if listed is None else (listed, cursor)

    async def call_tool(
        self, name: str, args: dict[str, Any], continuations: list[dict[str, Any]] | None = None
    ) -> dict[str, Any]:
        assert self._session
        call = _ToolCall()
        token = _TOOL_CALL.set(call)
        try:
            return await call_tool_sdk(
                self._session,
                self.target,
                self._request,
                name,
                args,
                call.verified_error,
                continuations,
            )
        finally:
            if call.request_id is not None:
                self._tool_calls.pop(call.request_id, None)
            _TOOL_CALL.reset(token)

    async def _cleanup(self) -> None:
        await finish_despite_cancel(self._stop_process())

    async def _stop_process(self) -> None:
        process = self._process
        deadline = asyncio.get_running_loop().time() + self.target.budgets.shutdown_seconds
        if process:
            # macOS answers EPERM, not ESRCH, for a group whose only member is a zombie.
            gone = (ProcessLookupError, PermissionError)
            with suppress(*gone):
                os.killpg(process.pid, signal.SIGTERM)
            # Observe the leader's exit before killing the rest of the group.
            while process.returncode is None:
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    break
                await asyncio.sleep(min(0.01, remaining))
            # Descendants may survive even when the group leader has already exited.
            with suppress(*gone):
                os.killpg(process.pid, signal.SIGKILL)
            # Process.wait() is no use here: before Python 3.13.13 or so it also waits for the
            # pipes, which a descendant that left the group can hold open for as long as it likes.
            limit = asyncio.get_running_loop().time() + KILL_SECONDS
            while process.returncode is None and asyncio.get_running_loop().time() < limit:
                await asyncio.sleep(0.01)
            if process.returncode is None:
                self._fail(TargetError("the target process could not be stopped"), observation=True)
        readers = self._tasks[:2]
        if readers:
            _, pending = await asyncio.wait(
                readers, timeout=max(0, deadline - asyncio.get_running_loop().time())
            )
            if pending:
                self._fail(
                    BudgetExceeded("target output did not finish within shutdown deadline"),
                    observation=True,
                )
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        if process:
            # Lets go of pipes a surviving descendant still holds. asyncio offers no public way.
            cast(Any, process)._transport.close()

    async def _close_stdin(self) -> None:
        """Close the server's input and see whether it exits on its own, as stdio servers should.

        Only a server still running at the end of a clean session is judged; one that already
        stopped, or a session that failed, says nothing about how it handles shutdown.
        """
        process = self._process
        if process is None or process.returncode is not None or process.stdin is None:
            return
        try:
            process.stdin.close()
        except OSError:
            return
        loop = asyncio.get_running_loop()
        started = loop.time()
        while process.returncode is None and loop.time() - started < STDIN_CLOSE_GRACE:
            await asyncio.sleep(0.02)
        self.shutdown = {
            "exited_on_stdin_close": process.returncode is not None,
            "seconds": round(loop.time() - started, 2),
            "grace_seconds": STDIN_CLOSE_GRACE,
        }

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self._closing = True
        try:
            if self._session:
                await self._session.__aexit__(None, None, None)
            if exc_type is None:
                await self._close_stdin()
        finally:
            await self._cleanup()
        if (
            exc_type is None
            and self._observation_failure is not None
            and self._observation_failure is not self._delivered_observation_failure
        ):
            error = self._observation_failure
            raise type(error)(self._redact(str(error)))
