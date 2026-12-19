"""Shared version-aware SDK operations for Falter transports."""

import json
from collections.abc import Awaitable, Callable
from typing import Any, cast

import mcp_types as types
from mcp import ClientSession

# Private SDK module; the SDK is pinned exactly (mcp==2.3.0) so this cannot move silently.
from mcp.client._probe import negotiate_auto
from pydantic import TypeAdapter

from falter.errors import BudgetExceeded as BudgetExceeded
from falter.errors import TargetError as TargetError
from falter.models import TargetConfig

Request = Callable[[Any, float], Awaitable[Any]]
Verifier = Callable[[Exception], dict[str, Any] | None]
_TOOL_RESULT: TypeAdapter[Any] = TypeAdapter(
    cast(Any, types.InputRequiredResult | types.CallToolResult)
)


def _describe_modern(session: ClientSession, result: Any) -> dict[str, Any]:
    raw = result.model_dump(by_alias=True, mode="json", exclude_none=True)
    return {
        **raw,
        "protocolVersion": session.protocol_version,
        "serverInfo": session.server_info.model_dump(by_alias=True, mode="json", exclude_none=True)
        if session.server_info
        else None,
    }


async def initialize_sdk(
    session: ClientSession, target: TargetConfig, request: Request
) -> dict[str, Any]:
    """Start the session in the requested era. `auto` records the era the server chose."""
    if target.protocol_revision == "auto":
        await request(negotiate_auto(session), target.budgets.startup_seconds)
        if session.discover_result is not None:
            return _describe_modern(session, session.discover_result)
        legacy = session.initialize_result
        if legacy is None:
            raise TargetError("era negotiation finished without a handshake result")
        return legacy.model_dump(by_alias=True, mode="json", exclude_none=True)
    if target.protocol_revision == "2026-07-28":
        result = await request(session.discover(), target.budgets.startup_seconds)
        if session.protocol_version != target.protocol_revision:
            raise TargetError(
                f"protocol revision mismatch: expected {target.protocol_revision}, "
                f"got {session.protocol_version}"
            )
        return _describe_modern(session, result)
    result = await request(session.initialize(), target.budgets.startup_seconds)
    if result.protocol_version != target.protocol_revision:
        raise TargetError(
            f"protocol revision mismatch: expected {target.protocol_revision}, "
            f"got {result.protocol_version}"
        )
    return cast(dict[str, Any], result.model_dump(by_alias=True, mode="json", exclude_none=True))


async def list_tools_sdk(
    session: ClientSession, target: TargetConfig, request: Request
) -> list[dict[str, Any]]:
    tools: list[dict[str, Any]] = []
    cursor: str | None = None
    seen: set[str] = set()
    while True:
        params = types.PaginatedRequestParams(cursor=cursor) if cursor is not None else None
        result = await request(session.list_tools(params=params), target.budgets.call_seconds)
        tools.extend(
            tool.model_dump(by_alias=True, mode="json", exclude_none=True) for tool in result.tools
        )
        cursor = result.next_cursor
        if cursor is None:
            return tools
        if cursor in seen:
            raise TargetError("target repeated a pagination cursor")
        seen.add(cursor)


async def call_tool_sdk(
    session: ClientSession,
    target: TargetConfig,
    request: Request,
    name: str,
    args: dict[str, Any],
    verifier: Verifier | None = None,
    continuations: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    # Avoid SDK convenience method: synchronous schema validation is not bounded.
    responses: Any = None
    state: str | None = None
    supplied = continuations or []
    round_number = 0
    while True:
        call = types.CallToolRequest(
            params=types.CallToolRequestParams(
                name=name,
                arguments=args,
                input_responses=responses,
                request_state=state,
            )
        )
        try:
            result = await request(
                session.send_request(call, _TOOL_RESULT), target.budgets.call_seconds
            )
        except TargetError as exc:
            error = verifier(exc) if verifier else None
            if error is None:
                raise
            return {"isError": True, "content": [], "falter_rpc_error": error}
        if not isinstance(result, types.InputRequiredResult):
            return cast(
                dict[str, Any], result.model_dump(by_alias=True, mode="json", exclude_none=True)
            )
        if round_number >= target.budgets.mrtr_rounds or round_number >= len(supplied):
            raise TargetError(
                "tool requires additional input; continuation budget or supplied "
                "responses exhausted"
            )
        answer = supplied[round_number]
        requests = result.input_requests or {}
        if not isinstance(answer, dict) or set(answer) != set(requests):
            raise TargetError("continuation response IDs must match server input requests")
        try:
            json.dumps(answer, allow_nan=False)
            validated: dict[str, Any] = {}
            for key, item in requests.items():
                if item.method == "elicitation/create":
                    adapter: TypeAdapter[Any] = TypeAdapter(types.ElicitResult)
                elif item.method == "roots/list":
                    adapter = TypeAdapter(types.ListRootsResult)
                elif item.method == "sampling/createMessage":
                    adapter = TypeAdapter(
                        cast(Any, types.CreateMessageResult | types.CreateMessageResultWithTools)
                    )
                else:
                    raise TargetError("unsupported server input request")
                validated[key] = adapter.validate_python(answer[key], by_name=False)
            responses = validated
        except (TypeError, ValueError, RecursionError) as exc:
            raise TargetError("invalid continuation response") from exc
        state = result.request_state
        round_number += 1
