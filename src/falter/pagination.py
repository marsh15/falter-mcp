"""Evaluate an explicit ordered pagination contract against a seeded dataset."""

from typing import Any

from falter.models import PaginationContract
from falter.observations import json_equal


def observe_pagination(
    contract: PaginationContract,
    arguments: list[dict[str, Any]],
    responses: list[dict[str, Any]],
) -> tuple[bool, dict[str, Any], dict[str, Any]]:
    """Compare predeclared cursors and complete items without authorizing new calls."""
    expected = {
        "items": contract.expected_items,
        "next_cursors": [item[contract.cursor_argument] for item in arguments[1:]] + [None],
        "page_count": len(arguments),
    }
    actual: dict[str, Any] = {"items": [], "next_cursors": [], "page_count": len(responses)}
    valid = len(responses) == len(arguments)
    initial_cursor = arguments[0].get(contract.cursor_argument)
    seen = {initial_cursor} if isinstance(initial_cursor, str) else set()
    for response in responses:
        content = response.get("structuredContent")
        if not isinstance(content, dict):
            valid = False
            actual["next_cursors"].append({"missing_structured_content": True})
            continue
        items = content.get(contract.items_field)
        if isinstance(items, list):
            actual["items"].extend(items)
        else:
            valid = False
        if contract.next_cursor_field not in content:
            actual["next_cursors"].append({"missing_cursor": True})
            valid = False
            continue
        cursor = content[contract.next_cursor_field]
        actual["next_cursors"].append(cursor)
        if cursor is not None:
            if not isinstance(cursor, str) or not cursor or cursor in seen:
                valid = False
            else:
                seen.add(cursor)
        if response.get("isError", False):
            valid = False
    return valid and json_equal(actual, expected), expected, actual
