"""Paired injected structured-output contract benchmark; not an upstream scan."""

import json
import os
import sys
from pathlib import Path
from typing import Any

from falter.models import Profile, TargetConfig
from falter.runner import run

# Each tuple is (name, value schema, clean value, mutant value).
CASES: list[tuple[str, dict[str, Any], Any, Any]] = [
    ("type", {"type": "integer"}, 1, "1"),
    ("required", {"type": "object", "required": ["a"]}, {"a": 1}, {}),
    ("enum", {"enum": ["red", "blue"]}, "red", "green"),
    ("const", {"const": 2}, 2, 3),
    ("minimum", {"type": "number", "minimum": 2}, 2, 1),
    ("maximum", {"type": "number", "maximum": 2}, 2, 3),
    ("exclusive_minimum", {"type": "number", "exclusiveMinimum": 2}, 3, 2),
    ("exclusive_maximum", {"type": "number", "exclusiveMaximum": 2}, 1, 2),
    ("multiple_of", {"type": "number", "multipleOf": 2}, 4, 3),
    ("min_length", {"type": "string", "minLength": 2}, "ab", "a"),
    ("max_length", {"type": "string", "maxLength": 2}, "ab", "abc"),
    ("pattern", {"type": "string", "pattern": "^a"}, "abc", "xbc"),
    ("min_items", {"type": "array", "minItems": 2}, [1, 2], [1]),
    ("max_items", {"type": "array", "maxItems": 1}, [1], [1, 2]),
    ("unique_items", {"type": "array", "uniqueItems": True}, [1, 2], [1, 1]),
    ("contains", {"type": "array", "contains": {"const": 1}}, [1], [2]),
    (
        "min_contains",
        {"type": "array", "contains": {"type": "integer"}, "minContains": 2},
        [1, 2],
        [1],
    ),
    (
        "max_contains",
        {"type": "array", "contains": {"type": "integer"}, "maxContains": 1},
        [1],
        [1, 2],
    ),
    ("prefix_items", {"type": "array", "prefixItems": [{"type": "integer"}]}, [1], ["x"]),
    ("items", {"type": "array", "items": {"type": "integer"}}, [1], ["x"]),
    ("min_properties", {"type": "object", "minProperties": 1}, {"a": 1}, {}),
    ("max_properties", {"type": "object", "maxProperties": 1}, {"a": 1}, {"a": 1, "b": 2}),
    (
        "additional_properties",
        {"type": "object", "properties": {"a": {}}, "additionalProperties": False},
        {"a": 1},
        {"b": 1},
    ),
    ("property_names", {"type": "object", "propertyNames": {"pattern": "^a"}}, {"a": 1}, {"b": 1}),
    (
        "dependent_required",
        {"type": "object", "dependentRequired": {"a": ["b"]}},
        {"a": 1, "b": 2},
        {"a": 1},
    ),
    ("all_of", {"allOf": [{"type": "integer"}, {"minimum": 1}]}, 2, 0),
    ("any_of", {"anyOf": [{"const": 1}, {"const": 2}]}, 1, 3),
    ("one_of", {"oneOf": [{"type": "number"}, {"type": "integer"}]}, 1.5, 1),
    ("not", {"not": {"type": "string"}}, 1, "x"),
    (
        "if_then_else",
        {"if": {"type": "integer"}, "then": {"minimum": 2}, "else": {"const": "ok"}},
        2,
        1,
    ),
    (
        "unevaluated_properties",
        {"type": "object", "properties": {"a": {}}, "unevaluatedProperties": False},
        {"a": 1},
        {"b": 1},
    ),
]


async def _schema_benchmark(output: Path) -> dict[str, Any]:
    """Run each clean control and injected defect, persisting private evidence bundles."""
    if output.exists():
        raise ValueError("benchmark output already exists")
    output.mkdir(mode=0o700, parents=True)
    script = Path(__file__).resolve()
    profile = Profile.model_validate(
        {
            "schema_version": "1",
            "id": "benchmark",
            "version": "1",
            "target_identity": "falter-benchmark-v1",
            "tool_allowlist": ["read"],
            "scenarios": [
                {
                    "id": "contract",
                    "tool": "read",
                    "arguments": {},
                    "output_only": True,
                }
            ],
        }
    )
    cases: list[dict[str, Any]] = []
    for name, value_schema, clean, mutant in CASES:
        schema = {"type": "object", "properties": {"v": value_schema}, "required": ["v"]}
        outcomes = {}
        emitted = {}
        for mode, value in (("clean", clean), ("mutant", mutant)):
            target = TargetConfig.model_validate(
                {
                    "schema_version": "1",
                    "id": "benchmark",
                    "command": [
                        sys.executable,
                        str(script),
                        "--target",
                        json.dumps(schema),
                        json.dumps({"v": value}),
                    ],
                    "maintainer_owned": True,
                    "protocol_revision": "2025-11-25",
                    "transport": "stdio",
                    "execution": "native",
                    "identity": "falter-benchmark-v1",
                    # This benchmark measures semantic detection, not startup latency.
                    "budgets": {"schema_seconds": 5},
                }
            )
            try:
                result = await run(target, profile, output / f"{name}-{mode}")
                check = next(
                    (c for c in result["checks"] if c["check_id"].startswith("SC002")), None
                )
                outcomes[mode] = check["outcome"] if check else "missing"
                emitted[mode] = any(
                    json.loads(message).get("result", {}).get("structuredContent") == {"v": value}
                    for observation in result["evidence"]
                    for message in observation.get("messages", [])
                )
            except Exception as exc:
                outcomes[mode] = f"error: {type(exc).__name__}"
                emitted[mode] = False
        clean_pass = outcomes["clean"] == "pass"
        activated = emitted.get("mutant", False)
        detected = outcomes["mutant"] == "fail"
        cases.append(
            {
                "id": name,
                "expected_check": "SC002",
                "eligible": True,
                "activated": activated,
                "detected": detected,
                "missed": activated and outcomes["mutant"] == "pass",
                "blocked": not activated
                or any(outcome not in {"pass", "fail"} for outcome in outcomes.values()),
                "false_positive_clean": outcomes["clean"] == "fail",
                "clean_pass": clean_pass,
                "outcomes": outcomes,
            }
        )
    return write_summary(output, cases, "structured-output-contracts")


def write_summary(output: Path, cases: list[dict[str, Any]], scope: str) -> dict[str, Any]:
    """Persist actual paired outcomes and their denominators in a private summary."""
    summary = {
        "schema_version": "1",
        "scope": scope,
        "validation_budget_seconds": 5,
        "cases": cases,
        "eligible": sum(case["eligible"] for case in cases),
        **{
            key: sum(bool(case[key]) for case in cases)
            for key in ("activated", "detected", "missed", "blocked", "false_positive_clean")
        },
    }
    summary["exit_code"] = (
        2
        if summary["blocked"]
        else 1
        if summary["missed"] or summary["false_positive_clean"]
        else 0
    )
    fd = os.open(output / "summary.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as file:
        json.dump(summary, file, indent=2)
        file.write("\n")
    return summary


async def benchmark(output: Path, suite: str = "schema") -> dict[str, Any]:
    """Run a selected controlled suite; source installation and upstream scans are excluded."""
    if suite not in {"schema", "behavior", "all"}:
        raise ValueError("benchmark suite must be schema, behavior, or all")
    if suite == "schema":
        return await _schema_benchmark(output)
    from falter.behavior_benchmark import benchmark_behavior

    if suite == "behavior":
        return await benchmark_behavior(output)
    if output.exists():
        raise ValueError("benchmark output already exists")
    output.mkdir(mode=0o700, parents=True)
    schema = await _schema_benchmark(output / "schema")
    behavior = await benchmark_behavior(output / "behavior")
    combined = []
    for name, result in (("schema", schema), ("behavior", behavior)):
        for case in result["cases"]:
            record = {**case, "id": f"{name}/{case['id']}", "suite": name}
            if "bundles" in record:
                record["bundles"] = {
                    mode: f"{name}/{path}" for mode, path in record["bundles"].items()
                }
            combined.append(record)
    return write_summary(output, combined, "schema-and-behavior-contracts")


def _controlled_target() -> None:
    schema, payload = json.loads(sys.argv[2]), json.loads(sys.argv[3])
    for line in sys.stdin:
        request = json.loads(line)
        if "id" not in request:
            continue
        method = request["method"]
        result: dict[str, Any]
        if method == "initialize":
            result = {
                "protocolVersion": "2025-11-25",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "falter-benchmark", "version": "1"},
            }
        elif method == "tools/list":
            result = {
                "tools": [
                    {"name": "read", "inputSchema": {"type": "object"}, "outputSchema": schema}
                ]
            }
        elif method == "tools/call":
            result = {"content": [], "structuredContent": payload, "isError": False}
        else:
            raise ValueError(method)
        print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}), flush=True)


if __name__ == "__main__" and len(sys.argv) == 4 and sys.argv[1] == "--target":
    _controlled_target()
