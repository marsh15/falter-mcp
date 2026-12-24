"""Bounded offline inspection of advertised JSON Schema 2020-12 documents."""

import json
from multiprocessing.connection import Connection
from time import monotonic
from typing import Any
from urllib.parse import urljoin

from falter.models import CheckResult, Outcome, validate_schema_resource_ids
from falter.secret_observer import shortened
from falter.worker import disposable_worker, ready

DIALECT = "https://json-schema.org/draft/2020-12/schema"
# Dialects Falter can validate, as (jsonschema validator class, referencing specification).
# Real servers declare more than one: pydantic emits 2020-12, zod-to-json-schema emits draft-07.
_DIALECTS = {
    DIALECT: ("Draft202012Validator", "DRAFT202012"),
    "https://json-schema.org/draft/2019-09/schema": ("Draft201909Validator", "DRAFT201909"),
    "http://json-schema.org/draft-07/schema": ("Draft7Validator", "DRAFT7"),
    "http://json-schema.org/draft-06/schema": ("Draft6Validator", "DRAFT6"),
    "http://json-schema.org/draft-04/schema": ("Draft4Validator", "DRAFT4"),
}


def dialect_key(value: Any) -> str | None:
    """The supported dialect a `$schema` value names, or None. A trailing # is ignored."""
    if not isinstance(value, str):
        return None
    normalized = value[:-1] if value.endswith("#") else value
    return normalized if normalized in _DIALECTS else None


def _worker(
    schema: dict[str, Any],
    validate: bool,
    instance: Any,
    resources: dict[str, dict[str, Any] | bool],
    dialect: str,
    connection: Connection,
) -> None:
    """Validate in a disposable process; the registry has no network retriever."""
    import jsonschema  # type: ignore[import-untyped]
    import referencing.jsonschema as referencing_dialects
    from jsonschema.exceptions import SchemaError  # type: ignore[import-untyped]
    from referencing import Registry, Resource
    from referencing.exceptions import Unresolvable

    validator_name, specification_name = _DIALECTS[dialect]
    Draft202012Validator = getattr(jsonschema, validator_name)  # noqa: N806
    DRAFT202012 = getattr(referencing_dialects, specification_name)  # noqa: N806
    ready(connection)

    try:
        try:
            Draft202012Validator.check_schema(schema)
        except SchemaError as exc:
            connection.send(
                ("fail", shortened(f"Invalid JSON Schema: {exc.message}", 2000), "schema")
            )
            return
        documents = {"urn:falter:schema": schema, **resources}
        roots = {}
        for uri, document in documents.items():
            if uri != "urn:falter:schema":
                try:
                    Draft202012Validator.check_schema(document)
                except SchemaError:
                    connection.send(
                        ("inconclusive", "A supplied schema resource is invalid", "schema")
                    )
                    return
            roots[uri] = Resource.from_contents(document, default_specification=DRAFT202012)
        # Reject competing IDs/anchors before Registry.crawl could overwrite one.
        identified = dict(roots)
        anchors = set()
        pending_ids = list(roots.items())
        while pending_ids:
            base, current = pending_ids.pop()
            uri = urljoin(base, current.id()) if current.id() is not None else base
            if current.id() is not None:
                if uri in identified and identified[uri].contents is not current.contents:
                    connection.send(("inconclusive", "Schema resource IDs are ambiguous", "schema"))
                    return
                identified[uri] = current
            if (
                isinstance(current.contents, dict)
                and "$schema" in current.contents
                and dialect_key(current.contents["$schema"]) != dialect
            ):
                connection.send(
                    ("unsupported", "Schema resource dialect is not supported", "schema")
                )
                return
            for anchor in current.anchors():
                key = (uri, anchor.name)
                if key in anchors:
                    connection.send(
                        ("inconclusive", "Schema resource anchors are ambiguous", "schema")
                    )
                    return
                anchors.add(key)
            pending_ids.extend((uri, child) for child in current.subresources())
        registry = Registry().with_resources(roots.items()).crawl()
        pending = [
            (resource, registry.resolver(uri).in_subresource(resource))
            for uri, resource in roots.items()
        ]
        while pending:
            current, current_resolver = pending.pop()
            contents = current.contents
            if isinstance(contents, dict):
                for keyword in ("$ref", "$dynamicRef"):
                    reference = contents.get(keyword)
                    if isinstance(reference, str):
                        try:
                            current_resolver.lookup(reference)
                        except Unresolvable:
                            connection.send(
                                (
                                    "unsupported",
                                    "A reference is unavailable in the offline registry",
                                    "schema",
                                )
                            )
                            return
            for child in current.subresources():
                pending.append((child, current_resolver.in_subresource(child)))
        if validate:
            validator = Draft202012Validator(schema, registry=registry)
            error = next(validator.iter_errors(instance), None)
            if error is not None:
                path = "/".join(str(part) for part in error.absolute_path)
                message = shortened(f"Instance at /{path}: {error.message}", 2000)
                connection.send(("fail", message, "instance"))
            else:
                connection.send(("pass", "Instance satisfies the schema", "instance"))
        else:
            connection.send(("pass", "Schema is valid and references resolve offline", "schema"))
    except Exception as exc:
        connection.send(
            ("inconclusive", f"Schema inspection failed: {type(exc).__name__}", "schema")
        )
    finally:
        connection.close()


def _result(check_id: str, outcome: Outcome, message: str, dialect: Any) -> CheckResult:
    return CheckResult(
        check_id=check_id,
        outcome=outcome,
        message=message,
        rule_basis="protocol_requirement",
        evidence={
            "dialect": dialect,
            "expected_dialect": DIALECT,
            "result": outcome.value,
            "expected": "Valid JSON Schema 2020-12 with references available offline",
            "observed": message,
        },
    )


def _check_size(value: Any, max_bytes: int, max_depth: int, label: str) -> str | None:
    try:
        stack: list[tuple[Any, int]] = [(value, 1)]
        # Never more than the encoded size. A value can hold one large object thousands of times,
        # which costs nothing until it is written out, so that is not attempted when it is too big.
        least = 0
        while stack:
            item, depth = stack.pop()
            if depth > max_depth:
                return f"{label} depth budget exceeded"
            least += 2  # Its brackets.
            if isinstance(item, dict):
                least += sum(len(key) for key in item if isinstance(key, str))
                children = list(item.values())
            elif isinstance(item, list):
                children = item
            else:
                break  # The value itself is no object or array.
            for child in children:
                if isinstance(child, (dict, list)):
                    stack.append((child, depth + 1))
                elif isinstance(child, str):
                    least += len(child)
                else:
                    # An integer can have thousands of digits: at least 3 for every 10 bits.
                    digits = child.bit_length() * 3 // 10 if isinstance(child, int) else 0
                    least += max(1, digits)
            if least > max_bytes:
                return f"{label} byte budget exceeded"
        encoded = json.dumps(value, ensure_ascii=True, allow_nan=False).encode()
    except (TypeError, ValueError, RecursionError):
        return f"{label} is not serializable JSON"
    if len(encoded) > max_bytes:
        return f"{label} byte budget exceeded"
    return None


def size_problem(value: Any, max_bytes: int, max_depth: int, label: str = "Schema") -> str | None:
    """Why a value is over budget, or None. For code that reads it before it is validated."""
    return _check_size(value, max_bytes, max_depth, label)


def _run(
    schema: Any,
    check_id: str,
    timeout_seconds: float,
    max_bytes: int,
    max_depth: int,
    validate: bool,
    instance: Any,
    max_instance_bytes: int,
    resources: dict[str, dict[str, Any] | bool] | None,
) -> CheckResult:
    if not isinstance(schema, dict):
        checked = _result(check_id, Outcome.FAIL, "Schema is not a JSON object", DIALECT)
        checked.evidence["phase"] = "schema"
        return checked
    dialect = schema.get("$schema", DIALECT)

    def result(outcome: Outcome, message: str, phase: str) -> CheckResult:
        checked = _result(check_id, outcome, message, dialect)
        checked.evidence["phase"] = phase
        if validate and phase == "instance":
            checked.evidence["expected"] = schema
        return checked

    if isinstance(dialect, str) and dialect_key(dialect) is None:
        return result(Outcome.UNSUPPORTED, "Schema dialect is not supported", "schema")
    chosen = dialect_key(dialect) or DIALECT
    problem = _check_size(schema, max_bytes, max_depth, "Schema")
    if problem:
        return result(Outcome.INCONCLUSIVE, problem, "schema")
    resources = resources or {}
    try:
        validate_schema_resource_ids(resources)
    except ValueError:
        return result(
            Outcome.INCONCLUSIVE, "Invalid supplied schema resource identifiers", "schema"
        )
    for document in resources.values():
        if (
            isinstance(document, dict)
            and isinstance(document.get("$schema"), str)
            and dialect_key(document["$schema"]) != chosen
        ):
            return result(Outcome.UNSUPPORTED, "Schema resource dialect is not supported", "schema")
        problem = _check_size(document, max_bytes, max_depth, "Schema resource")
        if problem:
            return result(Outcome.INCONCLUSIVE, problem, "schema")
    if resources and _check_size(
        {"schema": schema, "resources": resources}, max_bytes, max_depth + 2, "Schema resources"
    ):
        return result(Outcome.INCONCLUSIVE, "Combined schema resource budget exceeded", "schema")
    if validate:
        problem = _check_size(instance, max_instance_bytes, 64, "Instance")
        if problem:
            return result(Outcome.INCONCLUSIVE, problem, "instance")
    late = result(Outcome.INCONCLUSIVE, "Schema inspection deadline exceeded", "schema")
    if timeout_seconds <= 0:
        return late
    with disposable_worker(_worker, (schema, validate, instance, resources, chosen)) as receiver:
        if receiver is None:
            return result(Outcome.INCONCLUSIVE, "Schema worker did not start in time", "schema")
        deadline = monotonic() + timeout_seconds
        if not receiver.poll(timeout_seconds):
            return late
        try:
            outcome, message, phase = receiver.recv()
        except EOFError:
            return result(Outcome.INCONCLUSIVE, "Schema worker exited unexpectedly", "schema")
        if monotonic() >= deadline:
            return late
        return result(Outcome(outcome), message, phase)


def inspect_schema(
    schema: Any,
    check_id: str = "SC001",
    *,
    timeout_seconds: float = 1,
    max_bytes: int = 256 * 1024,
    max_depth: int = 64,
    resources: dict[str, dict[str, Any] | bool] | None = None,
) -> CheckResult:
    """Inspect a schema without fetching references or validating instances."""
    return _run(schema, check_id, timeout_seconds, max_bytes, max_depth, False, None, 0, resources)


def validate_instance(
    schema: dict[str, Any],
    instance: Any,
    check_id: str = "SC002",
    *,
    timeout_seconds: float = 1,
    max_bytes: int = 256 * 1024,
    max_depth: int = 64,
    max_instance_bytes: int = 2_097_152,
    resources: dict[str, dict[str, Any] | bool] | None = None,
) -> CheckResult:
    """Validate a JSON instance against a checked schema in an offline worker."""
    return _run(
        schema,
        check_id,
        timeout_seconds,
        max_bytes,
        max_depth,
        True,
        instance,
        max_instance_bytes,
        resources,
    )
