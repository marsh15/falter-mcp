"""See through the wrappers schema generators put around a parameter's real type."""

from typing import Any
from urllib.parse import unquote

MAX_REFERENCE_HOPS = 32
# A definition that many parameters share is read again for each of them, so what is read of it must
# be short: JSON Schema has seven types and lists none twice, and no real reference is this long.
MAX_TYPES = 7
MAX_REFERENCE_LENGTH = 4096
_CHOICES = ("anyOf", "oneOf", "allOf")
# What hints and probes read of a parameter. Nothing else is copied out of a shared definition: a
# server could give it thousands of keys, and thousands of parameters that each need a copy.
_READ = (
    *("type", "format", "enum", "const", "description", "properties", "required"),
    *("additionalProperties", "minimum", "maximum", "minLength", "maxLength"),
)


def local_reference(reference: Any, root: Any) -> dict[str, Any] | None:
    """The object a `#/...` reference names inside `root`, or None if there is none."""
    if not isinstance(reference, str) or not reference.startswith("#/"):
        return None
    if len(reference) > MAX_REFERENCE_LENGTH:
        return None
    node = root
    for part in unquote(reference[2:]).split("/"):
        part = part.replace("~1", "/").replace("~0", "~")
        if isinstance(node, dict) and part in node:
            node = node[part]
        elif isinstance(node, list) and _is_index(part) and int(part) < len(node):
            node = node[int(part)]
        else:
            return None
    return node if isinstance(node, dict) else None


def declared_types(schema: dict[str, Any]) -> list[Any]:
    """The types a schema allows, whether it names one or lists several. [None] if it has none."""
    kind = schema.get("type")
    return kind[:MAX_TYPES] if isinstance(kind, list) else [kind]


def _is_index(part: str) -> bool:
    return part.isascii() and part.isdigit() and len(part) < 10


def _is_null(branch: Any) -> bool:
    return isinstance(branch, dict) and branch.get("type") == "null"


class _Unwrapper:
    """Unwraps the parameters of one schema, reading a definition they share only once.

    A server chooses the schema, and this runs outside the workers a deadline can stop, so many
    parameters that name one large definition must not multiply its size.
    """

    def __init__(self, root: Any):
        self.root = root
        # Keyed by identity: every node is part of `root`, which outlives this object.
        self._inside: dict[int, dict[str, Any] | None] = {}
        self._done: dict[int, tuple[dict[str, Any], int]] = {}

    def _within(self, node: dict[str, Any]) -> dict[str, Any] | None:
        """What a node only wraps, or None if it is a real type or a choice of several."""
        if id(node) not in self._inside:
            inner = local_reference(node.get("$ref"), self.root)
            for keyword in _CHOICES:
                branches = node.get(keyword)
                if inner is None and isinstance(branches, list):
                    real = [branch for branch in branches if not _is_null(branch)]
                    if len(real) == 1 and isinstance(real[0], dict):
                        inner = real[0]
            self._inside[id(node)] = inner
        return self._inside[id(node)]

    def unwrap(self, schema: Any) -> dict[str, Any]:
        if not isinstance(schema, dict):
            return {}
        layers = [schema]
        while id(layers[-1]) not in self._done and (inner := self._within(layers[-1])) is not None:
            layers.append(inner)
            if len(layers) > MAX_REFERENCE_HOPS:
                return {}
        last = layers.pop()
        found, depth = self._done.setdefault(id(last), (last, 1))
        if len(layers) + depth > MAX_REFERENCE_HOPS:
            return {}
        for layer in reversed(layers):
            # What is written beside the wrapper, such as a description, describes the parameter.
            beside = {key: layer[key] for key in _READ if key in layer}
            if beside:
                found = {key: found[key] for key in (*_READ, *_CHOICES) if key in found} | beside
            depth += 1
            self._done[id(layer)] = found, depth
        return found


def unwrapped(schema: Any, root: Any) -> dict[str, Any]:
    """Follow local references and reduce `X or null` to X.

    Pydantic writes an optional string as `anyOf: [string, null]` and an enum or a nested model
    as a `$ref`. Without this, such a parameter has no visible type, and the hints and probes
    meant for it are silently left out. A choice between several real types stays as it is.
    """
    return _Unwrapper(root).unwrap(schema)


def parameters(input_schema: Any) -> dict[str, dict[str, Any]]:
    """Every declared parameter of a tool with its unwrapped schema."""
    unwrapper = _Unwrapper(input_schema)
    properties = unwrapper.unwrap(input_schema).get("properties")
    if not isinstance(properties, dict):
        return {}
    return {name: unwrapper.unwrap(schema) for name, schema in properties.items()}
