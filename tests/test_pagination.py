import copy

import pytest
from pydantic import ValidationError

from falter.models import PaginationContract, Scenario
from falter.pagination import observe_pagination


def contract(items=None):
    return PaginationContract(
        cursor_argument="cursor",
        items_field="items",
        next_cursor_field="next",
        expected_items=[1, 2, 3] if items is None else items,
    )


def pages():
    return [
        {"structuredContent": {"items": [1, 2], "next": "second"}},
        {"structuredContent": {"items": [3], "next": None}},
    ]


ARGUMENTS = [{"limit": 2}, {"limit": 2, "cursor": "second"}]


def test_complete_known_dataset_and_terminating_cursor():
    passed, expected, observed = observe_pagination(contract(), ARGUMENTS, pages())
    assert passed
    assert (
        observed
        == expected
        == {
            "items": [1, 2, 3],
            "next_cursors": ["second", None],
            "page_count": 2,
        }
    )


@pytest.mark.parametrize(
    "problem",
    [
        "missing-item",
        "duplicate-item",
        "order",
        "boolean",
        "cursor-loop",
        "cursor-mismatch",
        "missing-cursor",
        "wrong-items-type",
        "missing-content",
        "error",
        "missing-page",
        "extra-page",
    ],
)
def test_pagination_contract_violations(problem):
    responses = pages()
    if problem == "missing-item":
        responses[1]["structuredContent"]["items"] = []
    elif problem == "duplicate-item":
        responses[1]["structuredContent"]["items"] = [2, 3]
    elif problem == "order":
        responses[0]["structuredContent"]["items"] = [2, 1]
    elif problem == "boolean":
        responses[0]["structuredContent"]["items"] = [True, 2]
    elif problem == "cursor-loop":
        responses[1]["structuredContent"]["next"] = "second"
    elif problem == "cursor-mismatch":
        responses[0]["structuredContent"]["next"] = "unapproved"
    elif problem == "missing-cursor":
        responses[1]["structuredContent"].pop("next")
    elif problem == "wrong-items-type":
        responses[1]["structuredContent"]["items"] = {"value": 3}
    elif problem == "missing-content":
        responses[1] = {}
    elif problem == "error":
        responses[1]["isError"] = True
    elif problem == "missing-page":
        responses.pop()
    else:
        responses.append(copy.deepcopy(responses[-1]))
    assert not observe_pagination(contract(), ARGUMENTS, responses)[0]


def test_empty_intermediate_page_and_duplicate_data_can_be_legitimate():
    responses = pages()
    responses[0]["structuredContent"]["items"] = []
    responses[1]["structuredContent"]["items"] = [1, 1]
    assert observe_pagination(contract([1, 1]), ARGUMENTS, responses)[0]


def scenario():
    return {
        "id": "pages",
        "tool": "list",
        "arguments": {"limit": 2},
        "follow_up_calls": [{"id": "next", "tool": "list", "arguments": ARGUMENTS[1].copy()}],
        "pagination": contract().model_dump(),
        "expected_files": {"store.json": "seeded"},
    }


@pytest.mark.parametrize(
    "problem",
    [
        "one-call",
        "other-tool",
        "other-filter",
        "missing-cursor",
        "numeric-cursor",
        "repeat-cursor",
        "bound-cursor",
        "invalid-input",
        "output-only",
        "idempotency",
        "same-fields",
    ],
)
def test_invalid_pagination_configuration_is_rejected(problem):
    configured = scenario()
    following = configured["follow_up_calls"][0]
    if problem == "one-call":
        configured["follow_up_calls"] = []
    elif problem == "other-tool":
        following["tool"] = "other"
    elif problem == "other-filter":
        following["arguments"]["limit"] = 3
    elif problem == "missing-cursor":
        following["arguments"].pop("cursor")
    elif problem == "numeric-cursor":
        following["arguments"]["cursor"] = 2
    elif problem == "repeat-cursor":
        configured["arguments"]["cursor"] = "second"
    elif problem == "bound-cursor":
        following["arguments"]["cursor"] = "${env:CURSOR}"
    elif problem == "invalid-input":
        configured["argument_mode"] = "invalid"
    elif problem == "output-only":
        configured["output_only"] = True
    elif problem == "idempotency":
        configured["idempotency_key"] = "operation"
    else:
        configured["pagination"]["items_field"] = "next"
    with pytest.raises(ValidationError):
        Scenario(**configured)
