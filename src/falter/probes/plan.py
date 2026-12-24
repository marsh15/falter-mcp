"""Plan a small, bounded set of calls for one tool from its schema and recipe hints."""

import math
from dataclasses import dataclass
from typing import Any, Literal

from falter.probes.classify import ParamClass, classify_parameter, classify_tool
from falter.probes.shapes import declared_types, parameters, unwrapped

ProbeKind = Literal[
    "valid", "missing-required", "wrong-type", "extra-property", "boundary-min", "boundary-max"
]
MAX_STRING_BOUNDARY = 1024
_WRONG_VALUE: dict[str, Any] = {
    "string": 12345,
    "integer": "not-a-number",
    "number": "not-a-number",
    "boolean": "yes",
    "array": "not-a-list",
    "object": "not-an-object",
}


@dataclass(frozen=True)
class Probe:
    kind: ProbeKind
    arguments: dict[str, Any]
    reason: str


def _type_of(schema: Any) -> str | None:
    kinds = declared_types(schema) if isinstance(schema, dict) else []
    return next((item for item in kinds if item in _WRONG_VALUE), None)


def _fits(value: Any, schema: Any) -> bool:
    kind = _type_of(schema)
    if kind == "string":
        return isinstance(value, str)
    if kind == "boolean":
        return isinstance(value, bool)
    if kind in {"integer", "number"}:
        return isinstance(value, int | float) and not isinstance(value, bool)
    return False


def _hint_for(name: str, kind: ParamClass, hints: dict[str, Any], schema: Any) -> Any | None:
    for key in (name, kind.value):
        if key in hints and _fits(hints[key], schema):
            value = hints[key]
            # Relative path hints name seeded files under /work.
            if kind is ParamClass.PATH and isinstance(value, str) and not value.startswith("/"):
                value = f"/work/{value}"
            return value
    return None


def qualified_hints(tool: dict[str, Any], hints: dict[str, Any]) -> dict[str, Any]:
    """Hints written as `tool.parameter` for this tool, usable even when the schema is loose.

    Some servers advertise an empty or property-less input schema, so nothing in it names the
    parameters. The operator does. A qualified hint is used only when the schema declares no
    properties at all, or declares this parameter, so it cannot make a strictly described tool
    refuse the call.
    """
    properties = parameters(tool.get("inputSchema"))
    prefix = f"{tool.get('name')}."
    chosen: dict[str, Any] = {}
    for key, value in hints.items():
        if not key.startswith(prefix):
            continue
        parameter = key[len(prefix) :]
        if parameter and (not properties or parameter in properties):
            # Servers disagree on what a relative path is relative to, so a path is always
            # made absolute under /work, as for the unqualified hints.
            named = classify_parameter(parameter, {"type": "string"})
            if named is ParamClass.PATH and isinstance(value, str) and not value.startswith("/"):
                value = f"/work/{value}"
            chosen[parameter] = value
    return chosen


def apply_hints(
    arguments: dict[str, Any], input_schema: dict[str, Any], *sources: dict[str, Any]
) -> dict[str, Any]:
    """Replace guessed values with supplied ones where the type fits.

    An earlier source outranks a later one however each names the parameter: the operator's `url`
    is used for a parameter `uri` even if a listing returned a `uri`.

    An identifier the call does without is filled only by a hint with its own name: it is often a
    filter or an idempotency key, and any other record's id there changes what the call does.
    """
    classes = classify_tool(input_schema)
    chosen = dict(arguments)
    for name, schema in parameters(input_schema).items():
        kind = classes.get(name, ParamClass.OTHER)
        for hints in sources:
            if kind is ParamClass.ID and name not in arguments and name not in hints:
                continue
            value = _hint_for(name, kind, hints, schema)
            if value is not None:
                chosen[name] = value
                break
    return chosen


def _string_bound(value: Any) -> int | None:
    """A usable string length bound, or None.

    JSON numbers can arrive as floats (1e12, 4.0) or as inf and nan, so the cap is applied to
    the value itself before any string of that length is built.
    """
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if isinstance(value, float) and not (math.isfinite(value) and value.is_integer()):
        return None
    if not 0 <= value <= MAX_STRING_BOUNDARY:
        return None
    return int(value)


def _boundaries(base: dict[str, Any], properties: dict[str, Any]) -> list[Probe]:
    low: Probe | None = None
    high: Probe | None = None
    for name, schema in properties.items():
        kind = _type_of(schema)
        if kind in {"integer", "number"}:
            lower, upper = schema.get("minimum"), schema.get("maximum")
        elif kind == "string":
            lower = _string_bound(schema.get("minLength"))
            upper = _string_bound(schema.get("maxLength"))
        else:
            continue
        edges: list[tuple[Any, ProbeKind, str]] = [
            (lower, "boundary-min", "minimum"),
            (upper, "boundary-max", "maximum"),
        ]
        for bound, place, word in edges:
            if (low if place == "boundary-min" else high) is not None:
                continue
            if isinstance(bound, bool) or not isinstance(bound, int | float):
                continue
            value: Any = "a" * int(bound) if kind == "string" else bound
            probe = Probe(place, {**base, name: value}, f"{name} at its {word}")
            if place == "boundary-min":
                low = probe
            else:
                high = probe
    return [probe for probe in (low, high) if probe]


def plan_probes(
    tool: dict[str, Any],
    valid_cases: list[dict[str, Any]],
    hints: dict[str, Any],
    listed: dict[str, Any] | None = None,
) -> list[Probe]:
    """One plausible call, then a few that should be rejected, then boundary calls.

    `hints` are the operator's. `listed` are values an earlier tool returned, which rank below.

    `valid_cases` are generated arguments already checked against the schema. With none, the
    tool cannot be probed and the result is empty. Whether each invalid probe is really
    invalid is decided later by independent validation, so a wrong guess here is harmless.
    """
    declared = tool.get("inputSchema", {})
    properties = parameters(declared)
    schema = unwrapped(declared, declared)
    if not valid_cases and schema.get("required"):
        return []
    base = {
        **apply_hints(valid_cases[0] if valid_cases else {}, declared, hints, listed or {}),
        **qualified_hints(tool, hints),
    }
    probes = [Probe("valid", base, "plausible valid call")]
    required = [name for name in schema.get("required", []) if name in base]
    if required:
        without = {key: value for key, value in base.items() if key != required[0]}
        probes.append(Probe("missing-required", without, f"omit required {required[0]}"))
    for name, prop in properties.items():
        kind = _type_of(prop)
        if name in base and kind:
            probes.append(
                Probe(
                    "wrong-type", {**base, name: _WRONG_VALUE[kind]}, f"{name} has the wrong type"
                )
            )
            break
    if schema.get("additionalProperties") is False:
        probes.append(
            Probe(
                "extra-property",
                {**base, "__falter_unexpected_property__": None},
                "unexpected property",
            )
        )
    probes.extend(_boundaries(base, properties))
    unique: list[Probe] = []
    for probe in probes:
        if all(probe.arguments != seen.arguments for seen in unique):
            unique.append(probe)
    return unique
