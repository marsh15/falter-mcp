"""Build one plausible argument set from a tool's input schema, deterministically.

This does not need to be clever. Every call it produces is checked against the schema by an
independent validator before it is sent, so a wrong guess only means the tool is not probed.
"""

from typing import Any

MAX_DEPTH = 8
MAX_REPEAT = 64
# Values built in one call in total, across every level. Each level is bounded on its own, but
# nested arrays and wide objects multiply, so the whole tree needs a budget of its own.
MAX_NODES = 4096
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


def _resolve(schema: dict[str, Any], root: dict[str, Any], seen: tuple[str, ...]) -> dict[str, Any]:
    reference = schema.get("$ref")
    if reference is None:
        return schema
    if not isinstance(reference, str) or not reference.startswith("#/") or reference in seen:
        raise CannotSynthesize("unsupported or recursive $ref")
    node: Any = root
    for part in reference[2:].split("/"):
        part = part.replace("~1", "/").replace("~0", "~")
        if not isinstance(node, dict) or part not in node:
            raise CannotSynthesize("unresolvable $ref")
        node = node[part]
    if not isinstance(node, dict):
        raise CannotSynthesize("unresolvable $ref")
    return _resolve(node, root, (*seen, reference))


def _number(schema: dict[str, Any], integer: bool) -> int | float:
    low, high = schema.get("minimum"), schema.get("maximum")
    exclusive = schema.get("exclusiveMinimum")
    if isinstance(exclusive, int | float) and not isinstance(exclusive, bool):
        low = exclusive + 1 if integer else exclusive + 0.5
    if isinstance(low, int | float) and not isinstance(low, bool):
        value: int | float = low
    elif isinstance(high, int | float) and not isinstance(high, bool) and high < 1:
        value = high
    else:
        value = 1
    if isinstance(multiple := schema.get("multipleOf"), int | float) and multiple > 0:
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
    return _synthesize(schema, root, depth, seen, [MAX_NODES])


def _synthesize(
    schema: Any,
    root: dict[str, Any] | None,
    depth: int,
    seen: tuple[str, ...],
    budget: list[int],
) -> Any:
    # Charged before anything is built, so a schema that expands too far stops early.
    budget[0] -= 1
    if budget[0] < 0:
        raise CannotSynthesize("the schema expands beyond the synthesis budget")
    if schema is True or schema == {}:
        return "a"
    if not isinstance(schema, dict) or depth > MAX_DEPTH:
        raise CannotSynthesize("unsupported schema")
    root = root if root is not None else schema
    schema = _resolve(schema, root, seen)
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
                    continue
                try:
                    return _synthesize(branch, root, depth + 1, seen, budget)
                except CannotSynthesize:
                    continue
            raise CannotSynthesize(f"no usable {keyword} branch")
    if isinstance(schema.get("allOf"), list) and len(schema["allOf"]) == 1:
        return _synthesize(schema["allOf"][0], root, depth + 1, seen, budget)
    kind = schema.get("type")
    if isinstance(kind, list):
        kind = next((item for item in kind if item != "null"), None)
    if kind is None and "properties" in schema:
        kind = "object"
    if kind == "object":
        properties = schema.get("properties", {})
        required = schema.get("required", [])
        if not isinstance(properties, dict) or not isinstance(required, list):
            raise CannotSynthesize("unsupported object schema")
        return {
            name: _synthesize(properties.get(name, True), root, depth + 1, seen, budget)
            for name in required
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
        return [_synthesize(item, root, depth + 1, seen, budget) for _ in range(count)]
    raise CannotSynthesize("unsupported type")
