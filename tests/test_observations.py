import pytest

from falter.fixtures import FileFixture
from falter.models import Scenario
from falter.observations import json_equal, observe


@pytest.mark.parametrize("content", ['{"count":', "not json"])
def test_malformed_json_is_an_observed_postcondition_failure(content):
    scenario = Scenario(
        id="state", tool="update", arguments={}, expected_json_files={"state.json": {"count": 1}}
    )
    with FileFixture({"state.json": content}) as fixture:
        passed, expected, actual = observe(fixture, None, scenario, 1024)
    assert passed is False
    assert expected["json_files"]["state.json"] == {"count": 1}
    assert actual["json_files"]["state.json"] == {"invalid_json": True, "content": content}


@pytest.mark.parametrize(
    ("expected", "content", "matches"),
    [
        ({"values": [True]}, '{"values": [1]}', False),
        ({"values": [0]}, '{"values": [false]}', False),
        ({"count": 1}, '{"count": 1.0}', True),
        ({"values": [True, None]}, '{"values": [true, null]}', True),
        (None, "null", True),
    ],
)
def test_json_postconditions_preserve_json_types(expected, content, matches):
    scenario = Scenario(
        id="state", tool="update", arguments={}, expected_json_files={"state.json": expected}
    )
    with FileFixture({"state.json": content}) as fixture:
        passed, _, _ = observe(fixture, None, scenario, 1024)
    assert passed is matches


@pytest.mark.parametrize("matches", [True, False])
def test_deep_json_comparison_does_not_exhaust_the_python_stack(matches):
    actual, expected = 1, 1 if matches else True
    for _ in range(1500):
        actual = {"items": [actual]}
        expected = {"items": [expected]}
    assert json_equal(actual, expected) is matches
