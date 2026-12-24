"""Independent fixture postconditions shared by behavioral and negative-input checks."""

import json
from typing import Any

from falter.fixtures import FileFixture
from falter.http_fixture import ControlledHttpFixture
from falter.models import Scenario


def json_equal(actual: Any, expected: Any) -> bool:
    """Compare JSON trees without recursion, retaining JSON's boolean/number distinction."""
    pending = [(actual, expected)]
    while pending:
        left, right = pending.pop()
        if isinstance(left, bool) or isinstance(right, bool):
            if type(left) is not type(right) or left != right:
                return False
        elif isinstance(left, dict) or isinstance(right, dict):
            if (
                not isinstance(left, dict)
                or not isinstance(right, dict)
                or left.keys() != right.keys()
            ):
                return False
            pending.extend((left[key], right[key]) for key in left)
        elif isinstance(left, list) or isinstance(right, list):
            if not isinstance(left, list) or not isinstance(right, list) or len(left) != len(right):
                return False
            pending.extend(zip(left, right, strict=True))
        elif left != right:
            return False
    return True


def observe(
    fixture: FileFixture, backend: ControlledHttpFixture | None, scenario: Scenario, max_bytes: int
) -> tuple[bool, dict[str, Any], dict[str, Any]]:
    names = {**dict.fromkeys(scenario.expected_json_files, ""), **scenario.expected_files}
    raw = fixture.observe(names, max_bytes)
    # Keep the original simple file evidence shape for existing profiles.
    if not scenario.expected_json_files and scenario.expected_requests is None:
        return raw == scenario.expected_files, dict(scenario.expected_files), raw
    expected: dict[str, Any] = {"files": scenario.expected_files}
    actual: dict[str, Any] = {"files": {name: raw[name] for name in scenario.expected_files}}
    passed = actual["files"] == expected["files"]
    if scenario.expected_json_files:
        expected["json_files"] = scenario.expected_json_files
        actual["json_files"] = {}
        for name in scenario.expected_json_files:
            content = raw[name]
            if content is None:
                actual["json_files"][name] = {"missing_file": True}
                passed = False
            else:
                try:
                    actual["json_files"][name] = json.loads(content)
                except (ValueError, RecursionError):
                    actual["json_files"][name] = {"invalid_json": True, "content": content}
                    passed = False
                else:
                    passed = passed and json_equal(
                        actual["json_files"][name], scenario.expected_json_files[name]
                    )
    if scenario.expected_requests is not None:
        if backend is None:
            raise ValueError("HTTP expectations require a prepared backend")
        expected["requests"] = [request.model_dump() for request in scenario.expected_requests]
        actual["requests"] = backend.observe()
        passed = passed and actual["requests"] == expected["requests"]
    return passed, expected, actual
