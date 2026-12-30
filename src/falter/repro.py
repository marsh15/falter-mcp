"""Re-run one finding of an automatic scan, from a stored bundle, in a fresh server process."""

import time
from pathlib import Path
from typing import Any

from falter.artifacts import load_documents
from falter.auto import _rerun, _with_canaries
from falter.auto_checks import CONFIRMABLE, evaluate_auto, matching_check
from falter.models import Outcome, TargetConfig
from falter.reevaluate import _tool_trace
from falter.sandbox.canary import Canary
from falter.sandbox.recipe import Recipe, ScanSetup
from falter.sandbox.runtime import Sandbox, docker

MIN_PREFIX = 8


def find_finding(result: dict[str, Any], fingerprint: str) -> dict[str, Any]:
    if len(fingerprint) < MIN_PREFIX:
        raise ValueError(f"give at least {MIN_PREFIX} characters of the finding's fingerprint")
    matches = [f for f in result.get("findings", []) if f["fingerprint"].startswith(fingerprint)]
    if not matches:
        raise ValueError("no finding in this bundle has that fingerprint")
    if len(matches) > 1:
        raise ValueError("that fingerprint prefix matches more than one finding; use more of it")
    found: dict[str, Any] = matches[0]
    return found


async def _stored_sandbox(stored: dict[str, Any] | None) -> Sandbox | None:
    """Rebuild the sandbox a scan used: from its recipe if there is one, else its image."""
    if not stored:
        return None
    if stored.get("recipe"):
        return await Sandbox.from_recipe(Recipe.model_validate(stored["recipe"]))
    code, _ = await docker(["docker", "image", "inspect", stored["image"]])
    if code != 0:
        raise ValueError(f"the image {stored['image']} is not available and no recipe was stored")
    return Sandbox(image=stored["image"], command=list(stored["command"]))


async def reproduce(bundle: Path, fingerprint: str) -> dict[str, Any]:
    """Run the failing tool's exact stored probes again and say whether the check still fails.

    The stored target command is executed, so the caller must have authorized it. The bundle's
    hashes are verified, but the server itself is expected to have changed: that is the point
    of running this after a fix.
    """
    documents = load_documents(bundle)
    result, replay, trace = (
        documents["result.json"],
        documents["replay.json"],
        documents["trace.json"],
    )
    if result.get("scope") != "auto_execution" or trace.get("tier") != "auto":
        raise ValueError("only automatic-tier findings can be reproduced here; use replay instead")
    finding = find_finding(result, fingerprint)
    if not finding["check_id"].startswith(CONFIRMABLE):
        raise ValueError("this is an inspection finding; rerun the original scan to check it")
    stored = next((t for t in trace["tools"] if t["name"] == finding["tool"]), None)
    if stored is None:
        raise ValueError("the bundle has no stored calls for this finding's tool")
    if stored.get("not_repeatable"):
        raise ValueError(
            "this tool's calls or definition were too large to store whole; run the scan again"
        )
    target = TargetConfig.model_validate(replay["target"])
    setup = _with_canaries(ScanSetup.model_validate(replay["auto"]["setup"]), trace.get("canary"))
    sandbox = await _stored_sandbox(replay["auto"].get("sandbox"))
    deadline = time.monotonic() + target.budgets.scan_seconds
    beacon = None
    try:
        if sandbox is not None and any(probe.get("token") for probe in stored["probes"]):
            # The stored calls include outbound requests. Whatever the finding is about, they
            # repeat what happened only with the canary network running.
            beacon = await Canary.start(sandbox.scan_id)
        again, _, _ = await _rerun(target, _tool_trace(stored), setup, deadline, sandbox, beacon)
    finally:
        if beacon is not None:
            await beacon.stop()
    checks = await evaluate_auto([again], target.budgets, target.schema_resources)
    same = matching_check(checks, finding["check_id"])
    verdict = same.outcome if same else None
    cleanup_failed = again.container is not None and again.container.get("removed") is False
    if cleanup_failed or (verdict == Outcome.PASS and again.note):
        verdict = Outcome.INCONCLUSIVE
    shown = ["docker", "run", "...", sandbox.image, *sandbox.command] if sandbox else target.command
    return {
        "check_id": finding["check_id"],
        "fingerprint": finding["fingerprint"],
        "tool": finding["tool"],
        "reproduced": verdict == Outcome.FAIL,
        "ran": any(probe.sent for probe in again.probes),
        "note": again.note,
        "outcome": verdict.value if verdict is not None else None,
        "evidence": same.evidence if same else None,
        "command": shown,
    }
