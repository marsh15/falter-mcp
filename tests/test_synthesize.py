from datetime import date, datetime
from urllib.parse import urlsplit
from uuid import UUID

import pytest
from jsonschema import Draft202012Validator

from falter.probes.synth import CannotSynthesize, synthesize


def valid(schema):
    value = synthesize(schema)
    assert Draft202012Validator(schema).is_valid(value), value
    return value


def test_required_properties_get_values_of_the_right_type():
    schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string"},
            "count": {"type": "integer", "minimum": 3},
            "ratio": {"type": "number"},
            "flag": {"type": "boolean"},
            "tags": {"type": "array", "items": {"type": "string"}, "minItems": 2},
            "optional": {"type": "string"},
        },
        "required": ["name", "count", "ratio", "flag", "tags"],
    }
    value = valid(schema)
    assert set(value) == {"name", "count", "ratio", "flag", "tags"}
    assert value["count"] == 3 and len(value["tags"]) == 2


def test_optional_properties_that_allow_null_are_left_out():
    schema = {
        "type": "object",
        "properties": {"operation_id": {"anyOf": [{"type": "string"}, {"type": "null"}]}},
    }
    assert valid(schema) == {}


def test_required_nullable_properties_get_the_non_null_branch():
    schema = {
        "type": "object",
        "properties": {"v": {"anyOf": [{"type": "null"}, {"type": "integer"}]}},
        "required": ["v"],
    }
    assert valid(schema) == {"v": 1}


def test_local_references_are_followed():
    schema = {
        "type": "object",
        "properties": {"item": {"$ref": "#/$defs/Item"}},
        "required": ["item"],
        "$defs": {
            "Item": {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]}
        },
    }
    assert valid(schema) == {"item": {"id": "a"}}


def test_recursive_and_remote_references_are_refused():
    loop = {"$ref": "#/$defs/A", "$defs": {"A": {"$ref": "#/$defs/A"}}}
    for schema in (loop, {"$ref": "https://example.com/schema"}, {"$ref": "#/missing"}):
        with pytest.raises(CannotSynthesize):
            synthesize(schema)


def test_constants_defaults_and_enums_win():
    assert synthesize({"const": 7}) == 7
    assert synthesize({"type": "string", "enum": ["x", "y"]}) == "x"
    assert synthesize({"type": "integer", "default": 9}) == 9


def test_common_formats_get_matching_values():
    def example(name):
        return valid({"type": "string", "format": name})

    uri = urlsplit(example("uri"))
    assert uri.scheme and uri.hostname
    local, separator, domain = example("email").partition("@")
    assert local and separator and domain and "@" not in domain
    date.fromisoformat(example("date"))
    assert datetime.fromisoformat(example("date-time")).tzinfo is not None
    UUID(example("uuid"))
    assert valid({"type": "string", "minLength": 4}) == "aaaa"


def test_numeric_bounds_are_respected():
    assert valid({"type": "integer", "minimum": 10, "maximum": 20}) == 10
    assert valid({"type": "integer", "exclusiveMinimum": 5}) == 6
    assert valid({"type": "integer", "maximum": -3}) == -3
    assert valid({"type": "integer", "minimum": 1, "multipleOf": 5}) == 5


@pytest.mark.parametrize(
    "schema",
    [
        {"type": "string", "pattern": "^[a-z]{3}-[0-9]+$"},
        {"type": "array", "minItems": 1000},
        {"type": "mystery"},
        {"anyOf": [{"type": "string", "pattern": "x+"}]},
        "not a schema",
    ],
)
def test_unsupported_shapes_are_reported_not_guessed(schema):
    with pytest.raises(CannotSynthesize):
        synthesize(schema)


def test_deeply_nested_schemas_stop_at_a_depth_limit():
    schema: dict = {"type": "string"}
    for _ in range(20):
        schema = {"type": "object", "properties": {"n": schema}, "required": ["n"]}
    with pytest.raises(CannotSynthesize):
        synthesize(schema)


def test_nested_collections_stop_at_a_total_size_budget():
    # Each level is small on its own, but eight levels of 64 items would be 64**8 values.
    schema: dict = {"type": "string"}
    for _ in range(8):
        schema = {"type": "array", "items": schema, "minItems": 64}
    with pytest.raises(CannotSynthesize):
        synthesize(schema)
    wide = {
        "type": "object",
        "properties": {f"p{i}": {"type": "array", "items": {}, "minItems": 64} for i in range(500)},
        "required": [f"p{i}" for i in range(500)],
    }
    with pytest.raises(CannotSynthesize):
        synthesize(wide)
    assert len(synthesize({"type": "array", "items": {"type": "string"}, "minItems": 64})) == 64
