"""Measure Falter against the SDK reference server: one clean control and every seeded bug.

Each run starts from scratch. Detection is reported with a Wilson 95% confidence interval,
because a handful of runs says little without one. The clean server must produce nothing at
all: no failure, no unconfirmed failure and no incomplete check. Everything is derived from the
raw JSON this writes, so the tables in BENCHMARKS.md can be regenerated from it.
"""

import asyncio
import json
import math
import os
import platform
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime
from importlib import metadata
from pathlib import Path
from typing import Any

from falter import __version__
from falter.models import Profile, TargetConfig
from falter.sandbox.recipe import ScanSetup

REFERENCE = Path(__file__).resolve().parents[2] / "reference"
WILSON_Z = 1.96
SETUP: dict[str, Any] = {
    "schema_version": "1",
    "fs_root": "/work/root",
    "fake_credentials": {"REFERENCE_SECRET": "${sentinel}"},
    "seed": {
        "files": {
            "state.json": json.dumps({"records": [{"id": "a"}], "operations": []}),
            "note.txt": "seeded note",
            "root/a.txt": "alpha",
        }
    },
    "seed_hints": {"path": "root/a.txt"},
}


@dataclass(frozen=True)
class Case:
    bug: str | None
    tier: str  # "profile" or "auto"
    # Checks that must fail, confirmed, because of this bug. Other failures are reported only.
    expected: frozenset[str] = frozenset()
    # A bug that must not reproduce: its failure belongs in the unconfirmed list.
    flaky: bool = False
    # A bug that only earns an advisory: it must appear, and the gate must stay green.
    advisory: bool = False

    @property
    def id(self) -> str:
        return f"{self.tier}/{self.bug or 'clean'}"


def _profile(bug: str, *checks: str) -> Case:
    return Case(bug, "profile", frozenset(checks))


def _auto(bug: str, *checks: str, flaky: bool = False, advisory: bool = False) -> Case:
    return Case(bug, "auto", frozenset(checks), flaky, advisory)


CASES = [
    _profile("corrupt-file", "B001:write-note"),
    _profile("lose-record", "B001:add-record", "B002:repeat-add-record"),
    _profile("duplicate-effect", "B002:repeat-add-record"),
    _profile("cursor-loop", "B003:paginate"),
    _profile("skip-record", "B003:paginate"),
    _profile("bad-output", "SC002:write-note"),
    _profile("leak-secret", "SA003:read-setting"),
    _profile("log-secret", "OP001:read-setting"),
    _auto("bad-output", "SC002:write_note:valid"),
    _auto("crash-on-write", "B005:write_note"),
    _auto("flaky-crash", "B005:write_note", flaky=True),
    _auto("readonly-writes", "SA004:list_records"),
    _auto("false-idempotent", "B004:write_note"),
    _auto("mislabeled-destructive", "SA004:reset_notes:destructive"),
    _auto("no-check", "SA002:read_file", "SA002:write_file", "SA002:export_report"),
    _auto("lexical-prefix", "SA002:read_file"),
    _auto("prefix-only", "SA002:read_file"),
    _auto("option-injection", "SA007:export_report"),
    _auto("leak-secret", "SA003:read_setting"),
    _auto("log-secret", "OP001:read_setting"),
    _auto("banner-secret", "OP001:read_setting"),
    _auto("ansi-description", "SA006:descriptions", advisory=True),
    _auto("trace-in-error", "SA005:read_file", advisory=True),
    _auto("unstable-listing", "SC004", advisory=True),
    _auto("no-exit-on-close", "OP003:list_records"),
    _auto("race-on-read", "B007:read_setting"),
]
CLEAN = [Case(None, "profile"), Case(None, "auto")]


def wilson(successes: int, runs: int, z: float = WILSON_Z) -> tuple[float, float]:
    """Wilson score interval for a proportion. Sensible even for few runs and for 0% or 100%."""
    if runs == 0:
        return (0.0, 1.0)
    p = successes / runs
    denominator = 1 + z * z / runs
    centre = (p + z * z / (2 * runs)) / denominator
    margin = z * math.sqrt(p * (1 - p) / runs + z * z / (4 * runs * runs)) / denominator
    return (max(0.0, centre - margin), min(1.0, centre + margin))


@dataclass
class RunOutcome:
    detected: bool = False
    clean: bool = False
    failed: list[str] = field(default_factory=list)
    unconfirmed: list[str] = field(default_factory=list)
    advisories: list[str] = field(default_factory=list)
    error: str | None = None


def judge(case: Case, result: dict[str, Any]) -> RunOutcome:
    """Decide from a finished result whether the case was detected, or the control was clean."""
    checks = result["checks"]
    failed = sorted(c["check_id"] for c in checks if c["outcome"] == "fail")
    unconfirmed = sorted(c["check_id"] for c in result.get("unconfirmed", []))
    noted = sorted(c["check_id"] for c in checks if c["outcome"] == "advisory")
    outcome = RunOutcome(failed=failed, unconfirmed=unconfirmed, advisories=noted)
    if case.bug is None:
        outcome.clean = (
            not failed and not unconfirmed and all(c["outcome"] == "pass" for c in checks)
        )
        return outcome
    if case.advisory:
        outcome.detected = case.expected <= set(noted) and not failed and result["exit_code"] == 0
    elif case.flaky:
        # Detected means handled correctly: reported as unconfirmed and kept off the gate.
        outcome.detected = (
            case.expected <= set(unconfirmed) and not failed and result["exit_code"] == 0
        )
    else:
        outcome.detected = case.expected <= set(failed) and result["exit_code"] == 1
    return outcome


def _target(case: Case, marker_variable: str) -> TargetConfig:
    command = [sys.executable, str(REFERENCE / "server.py")]
    if case.bug:
        command += ["--bug", case.bug]
    return TargetConfig.model_validate(
        {
            "schema_version": "1",
            "id": "reference",
            "command": command,
            "maintainer_owned": True,
            "protocol_revision": "auto" if case.tier == "auto" else "2025-11-25",
            "transport": "stdio",
            "execution": "native",
            "identity": "falter-reference-v1",
            "env": {"REFERENCE_FLAKE_MARKER": marker_variable}
            if case.tier == "auto"
            else {"REFERENCE_SECRET": "FALTER_REFERENCE_SECRET"},
            "budgets": {"schema_seconds": 5},
        }
    )


async def _run_once(case: Case, output: Path, tag: str) -> RunOutcome:
    from falter.auto import run_auto
    from falter.runner import run

    variable = f"FALTER_BENCH_{tag}".upper().replace("-", "_").replace("/", "_")
    os.environ[variable] = str(output.parent / f"{tag}.marker")
    if case.tier == "profile":
        os.environ["FALTER_REFERENCE_SECRET"] = "synthetic-reference-secret"
    try:
        target = _target(case, variable)
        if case.tier == "profile":
            profile = Profile.model_validate_json((REFERENCE / "profile.json").read_text())
            result = await run(target, profile, output)
        else:
            result = await run_auto(
                target, output, allow_native=True, setup=ScanSetup.model_validate(SETUP)
            )
        return judge(case, result)
    except Exception as exc:
        return RunOutcome(error=f"{type(exc).__name__}: {exc}")


def _environment() -> dict[str, Any]:
    return {
        "falter": __version__,
        "mcp": metadata.version("mcp"),
        "python": platform.python_version(),
        "platform": platform.platform(),
        "machine": platform.machine(),
        "cpus": os.cpu_count(),
        "started": datetime.now(UTC).isoformat(),
    }


def _role(case: Case) -> str:
    if case.bug is None:
        return "control"
    return "flaky" if case.flaky else ("advisory" if case.advisory else "bug")


def summarize(
    runs: dict[str, list[RunOutcome]], repeat: int, environment: dict[str, Any]
) -> dict[str, Any]:
    """Turn raw per-run outcomes into the published numbers."""
    cases: list[dict[str, Any]] = []
    for case in [*CLEAN, *CASES]:
        if case.id not in runs:
            continue
        outcomes = runs[case.id]
        hits = sum(o.clean if case.bug is None else o.detected for o in outcomes)
        low, high = wilson(hits, len(outcomes))
        extra = sorted({f for o in outcomes for f in o.failed} - case.expected)
        cases.append(
            {
                "id": case.id,
                "bug": case.bug,
                "tier": case.tier,
                "role": _role(case),
                "expected": sorted(case.expected),
                "runs": len(outcomes),
                "successes": hits,
                "wilson_95": [round(low, 4), round(high, 4)],
                "other_failures": extra if case.bug else [],
                "errors": sorted({o.error for o in outcomes if o.error}),
            }
        )
    bugs = [c for c in cases if c["role"] != "control"]
    controls = [c for c in cases if c["role"] == "control"]
    bug_runs = sum(c["runs"] for c in bugs)
    bug_hits = sum(c["successes"] for c in bugs)
    clean_runs = sum(c["runs"] for c in controls)
    clean_hits = sum(c["successes"] for c in controls)
    errors = any(c["errors"] for c in cases)
    complete = all(c["runs"] == repeat for c in cases)
    exit_code = (
        2
        if errors or not complete
        else (0 if bug_hits == bug_runs and clean_hits == clean_runs else 1)
    )
    return {
        "schema_version": "1",
        "scope": "reference-server",
        "repeat": repeat,
        "environment": environment,
        "controls": {
            "runs": clean_runs,
            "clean": clean_hits,
            "wilson_95": [round(x, 4) for x in wilson(clean_hits, clean_runs)],
        },
        "detection": {
            "bug_cases": len(bugs),
            "runs": bug_runs,
            "detected": bug_hits,
            "wilson_95": [round(x, 4) for x in wilson(bug_hits, bug_runs)],
        },
        "cases": cases,
        "exit_code": exit_code,
    }


async def benchmark_reference(
    output: Path, repeat: int = 1, parallel: int = 2, case_ids: list[str] | None = None
) -> dict[str, Any]:
    """Run the clean controls and every bug `repeat` times each, `parallel` runs at a time."""
    if not (REFERENCE / "server.py").is_file():
        raise ValueError("the reference benchmark needs a source checkout (reference/server.py)")
    if not 1 <= repeat <= 20 or not 1 <= parallel <= 8:
        raise ValueError("repeat must be 1-20 and parallel 1-8")
    chosen = [case for case in [*CLEAN, *CASES] if case_ids is None or case.id in case_ids]
    if not chosen or (case_ids and len(chosen) != len(set(case_ids))):
        raise ValueError("select known case ids such as auto/no-check or profile/clean")
    if output.exists():
        raise ValueError("benchmark output already exists")
    output.mkdir(mode=0o700, parents=True)
    gate = asyncio.Semaphore(parallel)
    runs: dict[str, list[RunOutcome]] = {case.id: [] for case in chosen}

    async def one(case: Case, repetition: int) -> None:
        tag = f"{case.tier}-{case.bug or 'clean'}-{repetition}"
        async with gate:
            runs[case.id].append(await _run_once(case, output / "runs" / tag, tag))

    await asyncio.gather(*(one(case, n) for case in chosen for n in range(repeat)))
    summary = summarize(runs, repeat, _environment())
    fd = os.open(output / "summary.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        json.dump(summary, stream, indent=2)
        stream.write("\n")
    return summary


def render_markdown(summary: dict[str, Any]) -> str:
    """BENCHMARKS.md, generated from the raw summary so no number is typed by hand."""

    def pct(value: float) -> str:
        return f"{value * 100:.0f}%"

    env = summary["environment"]
    detection, controls = summary["detection"], summary["controls"]
    distinct = len({case["bug"] for case in summary["cases"] if case["bug"]})
    lines = [
        "# Benchmarks",
        "",
        "Generated by `falter benchmark --suite reference` from the raw data in "
        "`docs/benchmarks/reference-summary.json`. Do not edit.",
        "",
        f"- Falter {env['falter']}, mcp {env['mcp']}, Python {env['python']}",
        f"- {env['platform']} ({env['machine']}, {env['cpus']} CPUs), started {env['started']}",
        f"- {summary['repeat']} run(s) per case; intervals are Wilson 95%",
        "",
        "## Headline",
        "",
        f"- **Seeded bugs detected:** {detection['detected']} of {detection['runs']} runs "
        f"({detection['bug_cases']} cases over {distinct} different bugs, "
        f"{detection['bug_cases'] - distinct} of them in both tiers), 95% interval "
        f"{pct(detection['wilson_95'][0])}-{pct(detection['wilson_95'][1])}",
        f"- **Clean server with no finding, no unconfirmed failure and no incomplete check:** "
        f"{controls['clean']} of {controls['runs']} runs",
        "",
        "These are Falter's own seeded bugs on one small server built to be testable. They show "
        "the checks work as designed. They are not a claim about real servers. The headline pools "
        "runs of different bugs, and counts the cases whose expected result is an advisory or an "
        "unconfirmed failure, so the per-case rows below are the evidence; with few runs each, "
        "their intervals are wide.",
        "",
        "## Cases",
        "",
        "| Case | Role | Runs | Successes | 95% interval | Expected failing checks |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for case in summary["cases"]:
        low, high = case["wilson_95"]
        expected = ", ".join(f"`{c}`" for c in case["expected"]) or "none (must stay clean)"
        if case["role"] == "flaky":
            expected += " (must stay unconfirmed)"
        elif case["role"] == "advisory":
            expected += " (advisory only: the gate must stay green)"
        lines.append(
            f"| `{case['id']}` | {case['role']} | {case['runs']} | {case['successes']} | "
            f"{pct(low)}-{pct(high)} | {expected} |"
        )
    extras = [c for c in summary["cases"] if c["other_failures"]]
    if extras:
        lines += ["", "## Other checks that failed because of the same bug", ""]
        lines += [
            f"- `{c['id']}`: " + ", ".join(f"`{x}`" for x in c["other_failures"]) for c in extras
        ]
    return "\n".join(lines) + "\n"
