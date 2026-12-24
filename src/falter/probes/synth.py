"""Build one plausible argument set from a tool's input schema, deterministically.

This does not need to be clever. Every call it produces is checked against the schema by an
independent validator before it is sent, so a wrong guess only means the tool is not probed.
"""

from dataclasses import dataclass, field
from typing import Any

from falter.probes.shapes import MAX_REFERENCE_HOPS, declared_types, local_reference

MAX_DEPTH = 8
MAX_REPEAT = 64
# Values built in one call in total, across every level. Each level is bounded on its own, but
# nested arrays and wide objects multiply, so the whole tree needs a budget of its own.
MAX_NODES = 4096
# Past this a bound is no realistic argument, and arithmetic on it can overflow or turn into
# digits that cannot be written back as JSON.
MAX_NUMBER = 1e300
_FORMATS = {
    "uri": "https://example.com/",
    "url": "https://example.com/",
    "uri-reference": "/example",
    "email": "user@example.com",
    "date": "2026-01-01",
    "date-time": "2026-01-01T00:00:00Z",
    "time": "00:00:00",
    "uuid": "123e4567-e89b-12d3-a456-426614174000",
    "hostname": "example.com",
    "ipv4": "192.0.2.1",
}


class CannotSynthesize(Exception):
    """The schema uses a shape this simple builder does not handle."""


@dataclass
class _Work:
    """What one call may still build, and the references it has already looked up."""

    nodes: int = MAX_NODES
    found: dict[str, dict[str, Any] | None] = field(default_factory=dict)

    def charge(self) -> None:
        self.nodes -= 1
        if self.nodes < 0:
            raise CannotSynthesize("the schema expands beyond the synthesis budget")


def _resolve(
    schema: dict[str, Any], root: dict[str, Any], seen: tuple[str, ...], work: _Work
) -> dict[str, Any]:
    reference = schema.get("$ref")
    if reference is None:
        return schema
    if reference in seen or len(seen) >= MAX_REFERENCE_HOPS:
        raise CannotSynthesize("recursive or too deeply chained $ref")
    if not isinstance(reference, str):
        raise CannotSynthesize("unsupported $ref")
    if reference not in work.found:
        work.found[reference] = local_reference(reference, root)
    node = work.found[reference]
    if node is None:
        raise CannotSynthesize("unsupported or unresolvable $ref")
    return _resolve(node, root, (*seen, reference), work)


def _bound(schema: dict[str, Any], keyword: str) -> int | float | None:
    value = schema.get(keyword)
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if not -MAX_NUMBER <= value <= MAX_NUMBER:  # Also refuses NaN.
        raise CannotSynthesize(f"{keyword} is not a usable number")
    return value


def _number(schema: dict[str, Any], integer: bool) -> int | float:
    low, high = _bound(schema, "minimum"), _bound(schema, "maximum")
    exclusive = _bound(schema, "exclusiveMinimum")
    if exclusive is not None:
        low = exclusive + 1 if integer else exclusive + 0.5
    value: int | float = 1
    if low is not None:
        value = low
    elif high is not None and high < 1:
        value = high
    multiple = _bound(schema, "multipleOf")
    if multiple is not None and multiple > 0:
        value = multiple * -(-value // multiple)
    return int(value) if integer else value


def _string(schema: dict[str, Any]) -> str:
    if schema.get("format") in _FORMATS:
        return _FORMATS[schema["format"]]
    if "pattern" in schema:
        raise CannotSynthesize("pattern strings are not supported")
    length = schema.get("minLength")
    if isinstance(length, int) and not isinstance(length, bool) and 0 < length <= MAX_REPEAT:
        return "a" * length
    return "a"


def synthesize(
    schema: Any, root: dict[str, Any] | None = None, depth: int = 0, seen: tuple[str, ...] = ()
) -> Any:
    """Return a value that should satisfy `schema`, or raise CannotSynthesize."""
    return _synthesize(schema, root, depth, seen, _Work())


def _synthesize(
    schema: Any,
    root: dict[str, Any] | None,
    depth: int,
    seen: tuple[str, ...],
    work: _Work,
) -> Any:
    # Charged before anything is built, so a schema that expands too far stops early.
    work.charge()
    if schema is True or schema == {}:
        return "a"
    if not isinstance(schema, dict) or depth > MAX_DEPTH:
        raise CannotSynthesize("unsupported schema")
    root = root if root is not None else schema
    schema = _resolve(schema, root, seen, work)
    for keyword in ("const", "default"):
        if keyword in schema:
            return schema[keyword]
    if isinstance(schema.get("enum"), list) and schema["enum"]:
        return schema["enum"][0]
    for keyword in ("anyOf", "oneOf"):
        branches = schema.get(keyword)
        if isinstance(branches, list) and branches:
            for branch in branches:
                if isinstance(branch, dict) and branch.get("type") == "null":
                    work.charge()  # Passing it over takes time as well.
                    continue
                try:
                    return _synthesize(branch, root, depth + 1, seen, work)
                except CannotSynthesize:
                    continue
            raise CannotSynthesize(f"no usable {keyword} branch")
    if isinstance(schema.get("allOf"), list) and len(schema["allOf"]) == 1:
        return _synthesize(schema["allOf"][0], root, depth + 1, seen, work)
    kind = schema.get("type")
    if isinstance(kind, list):
        kind = next((item for item in declared_types(schema) if item != "null"), None)
    if kind is None and "properties" in schema:
        kind = "object"
    if kind == "object":
        properties = schema.get("properties", {})
        required = schema.get("required", [])
        if not isinstance(properties, dict) or not isinstance(required, list):
            raise CannotSynthesize("unsupported object schema")
        return {
            name: _synthesize(properties.get(name, True), root, depth + 1, seen, work)
            for name in dict.fromkeys(required)
        }
    if kind == "string":
        return _string(schema)
    if kind in {"integer", "number"}:
        return _number(schema, kind == "integer")
    if kind == "boolean":
        return False
    if kind == "null":
        return None
    if kind == "array":
        count = schema.get("minItems", 0)
        if not isinstance(count, int) or isinstance(count, bool) or count > MAX_REPEAT:
            raise CannotSynthesize("unsupported array length")
        item = schema.get("items", True)
        return [_synthesize(item, root, depth + 1, seen, work) for _ in range(count)]
    raise CannotSynthesize("unsupported type")
