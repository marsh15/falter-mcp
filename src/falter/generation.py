"""Offline, bounded generation of concrete tool-argument examples."""

import json
import multiprocessing
import time
from multiprocessing.connection import Connection
from typing import Any

MAX_CASE_BYTES = 2 * 1024 * 1024
MAX_RESULT_BYTES = 16 * 1024 * 1024

DIALECT = "https://json-schema.org/draft/2020-12/schema"
_ALLOWED = {
    "$schema",
    "title",
    "description",
    "type",
    "properties",
    "required",
    "additionalProperties",
    "items",
    "minItems",
    "maxItems",
    "uniqueItems",
    "minLength",
    "maxLength",
    "minimum",
    "maximum",
    "exclusiveMinimum",
    "exclusiveMaximum",
    "multipleOf",
    "enum",
    "const",
    "default",
}


def _unsupported(schema: dict[str, Any], max_depth: int) -> list[str]:
    unsupported: list[str] = []
    stack: list[tuple[Any, int, str]] = [(schema, 1, "$")]
    while stack:
        current, depth, path = stack.pop()
        if depth > max_depth:
            unsupported.append(f"{path}: depth limit exceeded")
            break
        if not isinstance(current, dict):
            unsupported.append(f"{path}: non-object schema unsupported")
            continue
        for key in current:
            if key not in _ALLOWED:
                unsupported.append(f"{path}: unsupported keyword {key}")
        if current.get("$schema", DIALECT) != DIALECT:
            unsupported.append(f"{path}: unsupported dialect")
        properties = current.get("properties", {})
        if isinstance(properties, dict):
            stack.extend((v, depth + 1, f"{path}.properties.{k}") for k, v in properties.items())
        for key in ("items", "additionalProperties"):
            if isinstance(current.get(key), dict):
                stack.append((current[key], depth + 1, f"{path}.{key}"))
    if schema.get("type") != "object":
        unsupported.append("$: tool arguments require an object schema")
    return unsupported


def _mutations(base: dict[str, Any], schema: dict[str, Any]) -> list[tuple[dict[str, Any], str]]:
    candidates: list[tuple[dict[str, Any], str]] = []
    for key in schema.get("required", []):
        if key in base:
            candidate = dict(base)
            del candidate[key]
            candidates.append((candidate, f"omit required property {key}"))
    for key, prop in schema.get("properties", {}).items():
        if not isinstance(prop, dict):
            continue
        values: tuple[Any, ...] = (None, {}, [], True, "", "invalid", -1, 0, 1, 1e100)
        for value in values:
            candidate = dict(base)
            candidate[key] = value
            candidates.append((candidate, f"alter property {key}"))
    candidate = dict(base)
    candidate["__falter_unexpected_property__"] = None
    candidates.append((candidate, "add an unexpected property"))
    return candidates


def _worker(
    schema: dict[str, Any],
    valid_count: int,
    invalid_count: int,
    seed: int,
    fixed: dict[str, Any],
    connection: Connection,
) -> None:
    from hypothesis import HealthCheck, given, settings
    from hypothesis import seed as hypothesis_seed
    from hypothesis_jsonschema import from_schema
    from jsonschema import Draft202012Validator  # type: ignore[import-untyped]
    from referencing import Registry

    try:
        Draft202012Validator.check_schema(schema)
        validator = Draft202012Validator(schema, registry=Registry())
        valid: list[dict[str, Any]] = []
        invalid: list[dict[str, Any]] = []
        seen_valid: set[str] = set()
        seen_invalid: set[str] = set()
        output_bytes = 1024
        limited = False
        emitted = False

        def emit() -> None:
            nonlocal emitted
            if emitted:
                return
            payload = {
                "valid": valid,
                "invalid": invalid,
                "unsupported": [],
                "incomplete": limited or len(valid) < valid_count or len(invalid) < invalid_count,
            }
            connection.send_bytes(json.dumps(payload, ensure_ascii=True, allow_nan=False).encode())
            emitted = True

        def add_case(destination: list[dict[str, Any]], case: dict[str, Any], key: str) -> bool:
            nonlocal output_bytes, limited
            case_bytes = len(key.encode("utf-8"))
            record_bytes = (
                len(json.dumps(case, ensure_ascii=True, allow_nan=False).encode("utf-8")) + 1
            )
            if case_bytes > MAX_CASE_BYTES or output_bytes + record_bytes > MAX_RESULT_BYTES:
                limited = True
                return False
            output_bytes += record_bytes
            destination.append(case)
            return True

        @hypothesis_seed(seed)
        @settings(
            max_examples=max(100, valid_count * 20),
            database=None,
            deadline=None,
            suppress_health_check=list(HealthCheck),
        )
        @given(from_schema(schema))
        def collect(generated: Any) -> None:
            if emitted:
                return
            if not isinstance(generated, dict):
                return
            arguments = {**generated, **fixed}
            if not validator.is_valid(arguments):
                return
            key = json.dumps(arguments, sort_keys=True, allow_nan=False)
            if key not in seen_valid and len(valid) < valid_count:
                seen_valid.add(key)
                add_case(valid, {"arguments": arguments, "validation": "valid"}, key)
            if len(invalid) < invalid_count:
                for candidate, reason in _mutations(arguments, schema):
                    if any(
                        k not in candidate
                        or json.dumps(candidate[k], sort_keys=True, allow_nan=False)
                        != json.dumps(v, sort_keys=True, allow_nan=False)
                        for k, v in fixed.items()
                    ):
                        continue
                    if not validator.is_valid(candidate):
                        key = json.dumps(candidate, sort_keys=True, allow_nan=False)
                        if key not in seen_invalid:
                            seen_invalid.add(key)
                            add_case(
                                invalid,
                                {"arguments": candidate, "reason": reason, "validation": "invalid"},
                                key,
                            )
                            if len(invalid) >= invalid_count:
                                break

            if len(valid) >= valid_count and len(invalid) >= invalid_count:
                # Return concrete cases as soon as the requested evidence exists.
                # The supervising process stops this disposable worker on receipt.
                emit()

        collect()
        emit()
    except Exception as exc:
        payload = {
            "valid": [],
            "invalid": [],
            "unsupported": [f"generation failed: {type(exc).__name__}"],
            "incomplete": True,
        }
        connection.send_bytes(json.dumps(payload).encode())
    finally:
        connection.close()


def generate_cases(
    schema: dict[str, Any],
    *,
    valid_count: int = 20,
    invalid_count: int = 20,
    seed: int = 0,
    fixed_arguments: dict[str, Any] | None = None,
    timeout_seconds: float = 5,
    max_bytes: int = 262144,
    max_depth: int = 64,
) -> dict[str, Any]:
    """Generate reproducible, independently checked cases without contacting a target."""
    started = time.monotonic()
    result: dict[str, Any] = {
        "schema_version": "1",
        "generator": "hypothesis-jsonschema",
        "seed": seed,
        "schema": schema,
        "valid": [],
        "invalid": [],
        "unsupported": [],
        "incomplete": True,
    }
    if not 0 <= valid_count <= 20 or not 0 <= invalid_count <= 20:
        raise ValueError("case counts must be between 0 and 20")
    fixed = fixed_arguments or {}
    try:
        payload = json.dumps([schema, fixed], ensure_ascii=True, allow_nan=False).encode()
    except (ValueError, TypeError, RecursionError):
        result["unsupported"] = ["schema or fixed arguments are not finite JSON"]
        return result
    if len(payload) > max_bytes:
        result["unsupported"] = ["schema and fixed arguments exceed byte budget"]
        return result
    result["unsupported"] = _unsupported(schema, max_depth)
    if result["unsupported"]:
        return result
    remaining = timeout_seconds - (time.monotonic() - started)
    if remaining <= 0:
        result["unsupported"] = ["generation deadline exceeded"]
        return result
    ctx = multiprocessing.get_context("spawn")
    receiver, sender = ctx.Pipe(duplex=False)
    process = ctx.Process(
        target=_worker, args=(schema, valid_count, invalid_count, seed, fixed, sender)
    )
    try:
        process.start()
        sender.close()
        remaining = max(0, timeout_seconds - (time.monotonic() - started))
        if receiver.poll(remaining):
            try:
                payload = receiver.recv_bytes(MAX_RESULT_BYTES)
                if time.monotonic() - started >= timeout_seconds:
                    result["unsupported"] = ["generation deadline exceeded"]
                else:
                    result.update(json.loads(payload))
            except (EOFError, OSError, ValueError):
                result["unsupported"] = ["generation worker exited unexpectedly"]
        else:
            result["unsupported"] = ["generation deadline exceeded"]
    finally:
        sender.close()
        receiver.close()
        if process.pid is not None:
            if process.is_alive():
                process.terminate()
                process.join(0.2)
            if process.is_alive():
                process.kill()
            process.join(0.2)
    return result
