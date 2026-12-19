import multiprocessing

from jsonschema import Draft202012Validator

from falter.generation import generate_cases

SCHEMA = {
    "type": "object",
    "properties": {
        "id": {"type": "integer", "minimum": 1, "maximum": 5},
        "name": {"type": "string", "minLength": 1, "maxLength": 4},
    },
    "required": ["id", "name"],
    "additionalProperties": False,
}


def test_cases_are_reproducible_and_independently_validated() -> None:
    first = generate_cases(SCHEMA, valid_count=4, invalid_count=4, seed=42, timeout_seconds=10)
    second = generate_cases(SCHEMA, valid_count=4, invalid_count=4, seed=42, timeout_seconds=10)
    assert first == second
    assert len(first["valid"]) == len(first["invalid"]) == 4
    validator = Draft202012Validator(SCHEMA)
    assert all(validator.is_valid(x["arguments"]) for x in first["valid"])
    assert all(not validator.is_valid(x["arguments"]) for x in first["invalid"])
    assert all(x["reason"] for x in first["invalid"])


def test_fixed_fields_and_finite_domain() -> None:
    schema = {
        "type": "object",
        "properties": {"id": {"const": "business"}},
        "required": ["id"],
        "additionalProperties": False,
    }
    result = generate_cases(
        schema,
        valid_count=3,
        invalid_count=3,
        fixed_arguments={"id": "business"},
        timeout_seconds=10,
    )
    assert len(result["valid"]) == 1
    assert result["incomplete"]
    assert all(
        case["arguments"]["id"] == "business" for case in result["valid"] + result["invalid"]
    )


def test_references_and_composition_are_unsupported() -> None:
    for schema in (
        {"type": "object", "$ref": "https://example.com/a"},
        {"type": "object", "allOf": []},
        {"type": "object", "$ref": "#/$defs/a"},
    ):
        result = generate_cases(schema)
        assert result["unsupported"] and result["incomplete"]
        assert not result["valid"] and not result["invalid"]


def test_deadline_and_worker_cleanup() -> None:
    before = {p.pid for p in multiprocessing.active_children()}
    result = generate_cases(SCHEMA, timeout_seconds=0.01)
    assert result["incomplete"] and "deadline" in result["unsupported"][0]
    assert {p.pid for p in multiprocessing.active_children()} <= before


def test_fixed_none_is_never_removed() -> None:
    schema = {
        "type": "object",
        "properties": {"id": {"type": "null"}},
        "required": ["id"],
        "additionalProperties": False,
    }
    result = generate_cases(
        schema, valid_count=1, invalid_count=2, fixed_arguments={"id": None}, timeout_seconds=10
    )
    assert result["valid"]
    assert all(
        "id" in case["arguments"] and case["arguments"]["id"] is None for case in result["invalid"]
    )


def test_oversized_fixed_argument_is_rejected() -> None:
    result = generate_cases(SCHEMA, fixed_arguments={"name": "x" * 300_000})
    assert result["incomplete"] and result["unsupported"]
    assert not result["valid"] and not result["invalid"]
