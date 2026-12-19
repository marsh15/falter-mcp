"""Paired controlled behavioral defects; no upstream targets or package installation."""

import json
import os
import sys
from pathlib import Path
from typing import Any

CASES = (
    "file-corruption",
    "json-boolean-confusion",
    "existing-record-loss",
    "duplicate-effect",
    "cursor-loop",
    "missing-page-record",
    "invalid-input-effect",
)
RECORDS = [{"id": name} for name in ("a", "b", "c", "d")]


def _family(case: str) -> str:
    return (
        "B002"
        if case == "duplicate-effect"
        else "B003"
        if case in {"cursor-loop", "missing-page-record"}
        else "SC003"
        if case == "invalid-input-effect"
        else "B001"
    )


def _profile_data(case: str) -> dict[str, Any]:
    scenario: dict[str, Any] = {
        "id": "contract",
        "tool": "act",
        "arguments": {"value": "expected"},
        "expected_files": {"note.txt": "expected"},
    }
    seed = {}
    if case == "json-boolean-confusion":
        scenario.update(
            arguments={}, expected_files={}, expected_json_files={"state.json": {"count": 1}}
        )
    elif case in {"existing-record-loss", "duplicate-effect"}:
        records = [{"id": "existing"}] if case == "existing-record-loss" else []
        seed = {"state.json": json.dumps({"records": records})}
        scenario.update(
            arguments={"id": "new"},
            expected_files={},
            expected_json_files={"state.json": {"records": [*records, {"id": "new"}]}},
        )
        if case == "duplicate-effect":
            scenario["arguments"]["operation_id"] = "synthetic-operation"
            scenario["idempotency_key"] = "operation_id"
            scenario["follow_up_calls"] = [
                {"id": "repeat", "tool": "act", "arguments": dict(scenario["arguments"])}
            ]
    elif case in {"cursor-loop", "missing-page-record"}:
        seed = {"state.json": json.dumps({"records": RECORDS})}
        scenario.update(
            arguments={"limit": 2},
            expected_files={},
            expected_json_files={"state.json": {"records": RECORDS}},
            follow_up_calls=[
                {"id": "second", "tool": "act", "arguments": {"limit": 2, "cursor": "2"}}
            ],
            pagination={
                "cursor_argument": "cursor",
                "items_field": "items",
                "next_cursor_field": "next_cursor",
                "expected_items": RECORDS,
            },
        )
    elif case == "invalid-input-effect":
        scenario.update(
            arguments={"value": 17}, argument_mode="invalid", expected_files={"effect.txt": None}
        )
    return {
        "schema_version": "1",
        "id": case,
        "version": "1",
        "target_identity": f"falter-behavior-benchmark-v1:{case}",
        "tool_allowlist": ["act"],
        "seed_files": seed,
        "scenarios": [scenario],
    }


def _activation_observation(case: str) -> dict[str, Any]:
    if case == "file-corruption":
        return {"note.txt": "corrupted"}
    if case == "invalid-input-effect":
        return {"effect.txt": "17"}
    if case in {"cursor-loop", "missing-page-record"}:
        return {
            "fixture": {"files": {}, "json_files": {"state.json": {"records": RECORDS}}},
            "pagination": {
                "items": RECORDS if case == "cursor-loop" else RECORDS[:-1],
                "next_cursors": ["2", "2" if case == "cursor-loop" else None],
                "page_count": 2,
            },
        }
    value = (
        {"count": True}
        if case == "json-boolean-confusion"
        else {
            "records": [{"id": "new"}] * (2 if case == "duplicate-effect" else 1),
        }
    )
    return {"files": {}, "json_files": {"state.json": value}}


async def benchmark_behavior(output: Path, *, case_ids: tuple[str, ...] = CASES) -> dict[str, Any]:
    """Observe each known defect independently of the evaluator's pass/fail decision."""
    from falter.benchmark import write_summary
    from falter.models import Profile, TargetConfig
    from falter.observations import json_equal
    from falter.runner import run

    if not case_ids or len(set(case_ids)) != len(case_ids) or not set(case_ids) <= set(CASES):
        raise ValueError("select distinct built-in behavioral benchmark cases")
    profiles = {case: Profile.model_validate(_profile_data(case)) for case in case_ids}
    if output.exists():
        raise ValueError("benchmark output already exists")
    output.mkdir(mode=0o700, parents=True)
    cases = []
    for case in case_ids:
        outcomes, exits, bundles = {}, {}, {}
        activated = False
        for mode in ("clean", "mutant"):
            name = f"{case}-{mode}"
            target = TargetConfig.model_validate(
                {
                    "schema_version": "1",
                    "id": case,
                    "command": [
                        sys.executable,
                        str(Path(__file__).resolve()),
                        "--target",
                        case,
                        mode,
                    ],
                    "maintainer_owned": True,
                    "protocol_revision": "2025-11-25",
                    "transport": "stdio",
                    "execution": "native",
                    "identity": profiles[case].target_identity,
                    "budgets": {"schema_seconds": 5},
                }
            )
            try:
                result = await run(target, profiles[case], output / name)
                check = next(
                    (
                        item
                        for item in result["checks"]
                        if item["check_id"].startswith(_family(case) + ":")
                    ),
                    None,
                )
                outcomes[mode] = check["outcome"] if check else "missing"
                exits[mode] = result["exit_code"]
                if mode == "mutant" and check:
                    activated = json_equal(
                        check["evidence"].get("observed"), _activation_observation(case)
                    )
            except Exception as exc:
                outcomes[mode] = f"error: {type(exc).__name__}"
                exits[mode] = 2
            if (output / name / "result.json").is_file():
                bundles[mode] = name
        cases.append(
            {
                "id": case,
                "expected_check": _family(case),
                "eligible": True,
                "activated": activated,
                "detected": activated and outcomes["mutant"] == "fail",
                "missed": activated and outcomes["mutant"] == "pass",
                "blocked": not activated
                or any(value not in {"pass", "fail"} for value in outcomes.values())
                or any(value not in {0, 1} for value in exits.values()),
                "false_positive_clean": outcomes["clean"] == "fail" or exits["clean"] == 1,
                "clean_pass": outcomes["clean"] == "pass" and exits["clean"] == 0,
                "outcomes": outcomes,
                "run_exits": exits,
                "bundles": bundles,
                "activation_basis": "independently observed fixture state or page trace",
            }
        )
    return write_summary(output, cases, "behavioral-contracts")


def _tool(case: str) -> dict[str, Any]:
    inputs: dict[str, Any] = {"type": "object", "properties": {}, "required": []}
    outputs: dict[str, Any] = {
        "type": "object",
        "properties": {"ok": {"type": "boolean"}},
        "required": ["ok"],
    }
    if case in {"file-corruption", "invalid-input-effect"}:
        inputs.update(properties={"value": {"type": "string"}}, required=["value"])
    elif case in {"existing-record-loss", "duplicate-effect"}:
        inputs.update(
            properties={"id": {"type": "string"}, "operation_id": {"type": "string"}},
            required=["id"],
        )
    elif case in {"cursor-loop", "missing-page-record"}:
        inputs.update(
            properties={"limit": {"type": "integer", "minimum": 1}, "cursor": {"type": "string"}},
            required=["limit"],
        )
        outputs["properties"].update(
            items={"type": "array"}, next_cursor={"type": ["string", "null"]}
        )
        outputs["required"] += ["items", "next_cursor"]
    return {"name": "act", "inputSchema": inputs, "outputSchema": outputs}


def _call(case: str, mutant: bool, arguments: dict[str, Any]) -> dict[str, Any]:
    root = Path(os.environ["FALTER_FIXTURE"])
    payload: dict[str, Any] = {"ok": True}
    if case == "invalid-input-effect":
        if not mutant:
            return {"content": [], "isError": True}
        (root / "effect.txt").write_text(str(arguments["value"]))
    elif case == "file-corruption":
        (root / "note.txt").write_text("corrupted" if mutant else arguments["value"])
    elif case == "json-boolean-confusion":
        (root / "state.json").write_text(json.dumps({"count": True if mutant else 1}))
    else:
        path = root / "state.json"
        records = json.loads(path.read_text())["records"]
        if case in {"cursor-loop", "missing-page-record"}:
            offset, limit = int(arguments.get("cursor", "0")), arguments["limit"]
            items = records[offset : offset + limit]
            cursor = str(offset + limit) if offset + limit < len(records) else None
            if mutant and offset:
                if case == "cursor-loop":
                    cursor = str(offset)
                else:
                    items = items[:-1]
            payload.update(items=items, next_cursor=cursor)
        else:
            if mutant and case == "existing-record-loss":
                records = []
            if case != "duplicate-effect" or mutant or not records:
                records.append({"id": arguments["id"]})
            path.write_text(json.dumps({"records": records}))
    return {"content": [], "structuredContent": payload, "isError": False}


def _controlled_target(case: str, mode: str) -> None:
    if case not in CASES or mode not in {"clean", "mutant"}:
        raise SystemExit("unknown controlled benchmark case")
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
                "serverInfo": {"name": "controlled-behavior", "version": "1"},
            }
        elif method == "tools/list":
            result = {"tools": [_tool(case)]}
        elif method == "tools/call":
            result = _call(case, mode == "mutant", request["params"]["arguments"])
        else:
            raise ValueError(method)
        print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}), flush=True)


if __name__ == "__main__" and len(sys.argv) == 4 and sys.argv[1] == "--target":
    _controlled_target(sys.argv[2], sys.argv[3])
