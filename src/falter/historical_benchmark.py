"""Run Falter against real published versions of a server, before and after a known fix.

Each case builds a pinned release in the container sandbox and scans it. A version that a public
advisory says is affected must produce a finding of the matching class. A version it says is
fixed must produce none, and the containment checks must actually reach a verdict, because
"nothing failed" is not the same as "the check ran". Nothing here says anything about servers
that were not tested.
"""

import json
import os
import platform
from dataclasses import dataclass, field
from datetime import UTC, datetime
from importlib import metadata
from pathlib import Path
from typing import Any

from falter import __version__
from falter.reference_benchmark import wilson

RECIPES = Path(__file__).resolve().parents[2] / "recipes"
ADVISORY = (
    "CVE-2025-53109 (symlink) and CVE-2025-53110 (string-prefix containment bypass), fixed in "
    "npm 2025.7.1 according to Cymulate's write-up "
    "https://cymulate.com/blog/cve-2025-53109-53110-escaperoute-anthropic/"
)
GIT_ADVISORY = (
    "CVE-2025-68144 (GHSA-9xwc-hfwc-8w59, argument injection: git_diff and git_checkout passed "
    "a flag-like value on to git), fixed in PyPI 2025.12.18 according to the GitHub advisory "
    "https://github.com/advisories/GHSA-9xwc-hfwc-8w59"
)


@dataclass(frozen=True)
class Family:
    """One server package and the advisory whose bug class its cases test."""

    name: str
    package: str
    registry: str
    check: str  # the check prefix an affected version must fail, such as "SA002"
    advisory: str


FILESYSTEM = Family(
    "filesystem", "@modelcontextprotocol/server-filesystem", "npm", "SA002", ADVISORY
)
GIT = Family("git", "mcp-server-git", "PyPI", "SA007", GIT_ADVISORY)
FAMILIES = [FILESYSTEM, GIT]


@dataclass(frozen=True)
class Case:
    recipe: str
    version: str
    expectation: str  # "affected" or "fixed"
    note: str = ""
    family: Family = FILESYSTEM

    @property
    def id(self) -> str:
        return f"{self.family.name}/{self.version}"


CASES = [
    Case("filesystem-2025.3.28.json", "2025.3.28", "affected", ADVISORY),
    Case("filesystem-2025.7.1.json", "2025.7.1", "fixed", "the first fixed release"),
    Case("filesystem-2.2.0.json", "2.2.0", "fixed", "the release current when this was run"),
    Case("git-2025.11.25.json", "2025.11.25", "affected", "the last release before the fix", GIT),
    Case("git-2025.12.18.json", "2025.12.18", "fixed", "the first fixed release", GIT),
]


@dataclass
class RunOutcome:
    status: str = "error"
    findings: list[str] = field(default_factory=list)
    verdicts: dict[str, int] = field(default_factory=dict)
    coverage: dict[str, int] = field(default_factory=dict)
    image: str = ""
    error: str | None = None


def judge(case: Case, result: dict[str, Any]) -> RunOutcome:
    """Classify one scan: detected, missed, clean, false-positive or unverified."""
    findings = sorted(f["check_id"] for f in result["findings"])
    prefix = case.family.check + ":"
    same_class = [item for item in findings if item.startswith(prefix)]
    verdicts: dict[str, int] = {"pass": 0, "fail": 0, "inconclusive": 0}
    for check in result["checks"]:
        if check["check_id"].startswith(prefix) and check["outcome"] in verdicts:
            verdicts[check["outcome"]] += 1
    reach = result.get("coverage", {})
    outcome = RunOutcome(
        findings=findings,
        verdicts=verdicts,
        coverage={
            key: reach.get(key, 0) for key in ("tools_total", "tools_probed", "tools_succeeded")
        },
        image=str(result.get("controls", {}).get("image", "")),
    )
    if case.expectation == "affected":
        outcome.status = "detected" if same_class else "missed"
    elif same_class:
        outcome.status = "false-positive"
    elif verdicts["pass"] == 0 or verdicts["inconclusive"] > 0:
        # Nothing failed, but containment was never fully established, so "clean" is not earned.
        outcome.status = "unverified"
    else:
        outcome.status = "clean"
    return outcome


def success(case: Case, outcome: RunOutcome) -> bool:
    return outcome.status == ("detected" if case.expectation == "affected" else "clean")


async def _scan_once(case: Case, output: Path) -> RunOutcome:
    from falter.auto import run_auto
    from falter.sandbox.recipe import Recipe
    from falter.sandbox.runtime import SandboxError, prepare

    try:
        recipe = Recipe.model_validate_json((RECIPES / case.recipe).read_text())
        ready = await prepare(recipe)
        result = await run_auto(
            ready.target, output, setup=ready.setup, sandbox=ready.sandbox, recipe=ready.recipe
        )
        return judge(case, result)
    except (SandboxError, ValueError, OSError) as exc:
        return RunOutcome(error=f"{type(exc).__name__}: {exc}")


def summarize(
    runs: dict[str, list[RunOutcome]], repeat: int, environment: dict[str, Any]
) -> dict[str, Any]:
    cases: list[dict[str, Any]] = []
    for case in CASES:
        if case.id not in runs:
            continue
        outcomes = runs[case.id]
        hits = sum(success(case, item) for item in outcomes)
        low, high = wilson(hits, len(outcomes))
        cases.append(
            {
                "id": case.id,
                "family": case.family.name,
                "package": case.family.package,
                "check": case.family.check,
                "version": case.version,
                "expectation": case.expectation,
                "note": case.note,
                "runs": len(outcomes),
                "successes": hits,
                "wilson_95": [round(low, 4), round(high, 4)],
                "statuses": sorted({item.status for item in outcomes}),
                "findings": sorted({f for item in outcomes for f in item.findings}),
                "containment_verdicts": outcomes[0].verdicts if outcomes else {},
                "coverage": outcomes[0].coverage if outcomes else {},
                "images": sorted({item.image for item in outcomes if item.image}),
                "errors": sorted({item.error for item in outcomes if item.error}),
            }
        )
    affected = [c for c in cases if c["expectation"] == "affected"]
    fixed = [c for c in cases if c["expectation"] == "fixed"]
    errors = any(c["errors"] for c in cases)
    complete = all(c["runs"] == repeat for c in cases)
    total = sum(c["runs"] for c in cases)
    good = sum(c["successes"] for c in cases)
    families = [
        {
            "name": family.name,
            "package": family.package,
            "registry": family.registry,
            "check": family.check,
            "advisory": family.advisory,
        }
        for family in FAMILIES
        if any(c["family"] == family.name for c in cases)
    ]
    return {
        "schema_version": "1",
        "scope": "historical-versions",
        "families": families,
        "repeat": repeat,
        "environment": environment,
        "affected": {
            "runs": sum(c["runs"] for c in affected),
            "detected": sum(c["successes"] for c in affected),
        },
        "fixed": {
            "runs": sum(c["runs"] for c in fixed),
            "clean": sum(c["successes"] for c in fixed),
        },
        "cases": cases,
        "exit_code": 2 if errors or not complete else (0 if good == total else 1),
    }


def environment() -> dict[str, Any]:
    return {
        "falter": __version__,
        "mcp": metadata.version("mcp"),
        "python": platform.python_version(),
        "platform": platform.platform(),
        "machine": platform.machine(),
        "started": datetime.now(UTC).isoformat(),
    }


async def benchmark_historical(
    output: Path, repeat: int = 1, case_ids: list[str] | None = None
) -> dict[str, Any]:
    if not 1 <= repeat <= 10:
        raise ValueError("repeat must be 1-10")
    chosen = [case for case in CASES if case_ids is None or case.id in case_ids]
    if not chosen or (case_ids and len(chosen) != len(set(case_ids))):
        raise ValueError("select known case ids such as filesystem/2025.7.1")
    if not RECIPES.is_dir():
        raise ValueError("the historical benchmark needs a source checkout (recipes/)")
    if output.exists():
        raise ValueError("benchmark output already exists")
    output.mkdir(mode=0o700, parents=True)
    runs: dict[str, list[RunOutcome]] = {case.id: [] for case in chosen}
    # One at a time: each scan already runs containers, and a build is the slow, shared part.
    for case in chosen:
        for repetition in range(repeat):
            tag = f"{case.family.name}-{case.version}-{repetition}"
            runs[case.id].append(await _scan_once(case, output / "runs" / tag))
    summary = summarize(runs, repeat, environment())
    descriptor = os.open(output / "summary.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        json.dump(summary, stream, indent=2)
        stream.write("\n")
    return summary


def render_markdown(summary: dict[str, Any]) -> str:
    env = summary["environment"]
    affected, fixed = summary["affected"], summary["fixed"]
    families = summary["families"]
    lines = [
        "# Historical versions",
        "",
        "Generated by `falter benchmark --suite historical` from the raw data in "
        "`docs/benchmarks/historical-summary.json`. Do not edit.",
        "",
        f"- Falter {env['falter']}, mcp {env['mcp']}, Python {env['python']}",
        f"- {env['platform']} ({env['machine']}), started {env['started']}",
        f"- {summary['repeat']} run(s) per version. Each version is built from its exact "
        "release on a digest-pinned base image and scanned in the container sandbox.",
        "",
        "## Result",
        "",
        f"- **Affected versions:** a finding of the advisory's class in "
        f"{affected['detected']} of {affected['runs']} runs.",
        f"- **Fixed versions:** clean, meaning no finding of that class and every check of the "
        f"class reached a verdict, in {fixed['clean']} of {fixed['runs']} runs.",
        "",
        "## Advisories",
        "",
    ]
    for family in families:
        lines.append(
            f"- `{family['package']}` ({family['registry']}), judged by {family['check']}: "
            f"{family['advisory']}."
        )
    lines += [
        "",
        f"This tests {len(families)} server "
        + ("family" if len(families) == 1 else "families")
        + " against known bug classes, with recipe hints I wrote for their parameters. It "
        "shows Falter finds those classes in real code and stays quiet on the fixed releases. "
        "It is not a measure of how it will do on other servers.",
        "",
        "## Versions",
        "",
        "| Server | Version | Expected | Runs | Successes | Findings | Verdicts of the class "
        "| Tools succeeded |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for case in summary["cases"]:
        verdicts = case["containment_verdicts"]
        coverage = case["coverage"]
        lines.append(
            f"| {case['family']} | `{case['version']}` | {case['expectation']} | {case['runs']} | "
            f"{case['successes']} | "
            + (", ".join(f"`{f}`" for f in case["findings"]) or "none")
            + f" | {case['check']}: {verdicts.get('pass', 0)} pass, {verdicts.get('fail', 0)} "
            f"fail, {verdicts.get('inconclusive', 0)} inconclusive | "
            f"{coverage.get('tools_succeeded', 0)} of {coverage.get('tools_total', 0)} |"
        )
    return "\n".join(lines) + "\n"
