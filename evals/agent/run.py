"""Replay reviewed shell actions locally. The model can only select an action by index."""

import argparse
import json
import os
import subprocess
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
CASES = json.loads((HERE / "cases.json").read_text())


def choose(guided, scratch):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ANTHROPIC_", "CLAUDE_"))}
    auth = json.loads(subprocess.check_output(["claude", "auth", "status"], env=env, cwd=scratch))
    if auth.get("authMethod") != "claude.ai" or auth.get("subscriptionType") != "pro":
        raise SystemExit("Requires a Claude Pro login")
    instructions = ["AGENTS.md", "CLAUDE.md", "SKILL.md"]
    if guided:
        instructions.append("guidance.md")
    prompt = "\n".join(f"{name}\n{(HERE / name).read_text()}" for name in instructions)
    options = []
    for i, case in enumerate(CASES):
        actions = [case["before"], case["after"]]
        if i % 2:
            actions.reverse()
        options.append({"task": case["task"], "actions": actions})
    raw = subprocess.check_output(
        [
            "claude",
            "-p",
            "--model",
            "claude-haiku-5-5",
            "--effort",
            "medium",
            "--no-session-persistence",
            "--tools",
            "",
            "--setting-sources",
            "project",
            "--strict-mcp-config",
            "--mcp-config",
            '{"mcpServers":{}}',
            "--system-prompt",
            (HERE / "system.txt").read_text(),
            prompt + "\n" + json.dumps(options),
        ],
        env=env,
        cwd=scratch,
        text=True,
        timeout=120,
    )
    indices = json.loads(raw.strip().removeprefix("```json").removesuffix("```"))
    if (
        not isinstance(indices, list)
        or len(indices) != len(CASES)
        or any(type(i) is not int or i not in (0, 1) for i in indices)
    ):
        raise ValueError("Expected one binary index per case")
    return [item["actions"][i] for item, i in zip(options, indices, strict=True)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["before", "after", "claude", "guided"])
    mode = parser.parse_args().mode
    with tempfile.TemporaryDirectory() as directory:
        scratch = Path(directory)
        (scratch / "release.md").write_text("publish_pypi\nredact\n")
        (scratch / "release.py").write_text("publish_pypi\nredact\n")
        (scratch / "ignore.txt").write_text("publish_pypi\nredact\n")
        actions = (
            choose(mode == "guided", scratch)
            if mode in ("claude", "guided")
            else [c[mode] for c in CASES]
        )
        score = 0
        for case, action in zip(CASES, actions, strict=True):
            cwd = {"scratch": scratch, "project": ROOT}[case["cwd"]]
            result = subprocess.run(
                ["zsh", "-f", "-c", action],
                cwd=cwd,
                env={
                    "PATH": "/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin",
                    "PYTHONNOUSERSITE": "1",
                },
                capture_output=True,
                text=True,
                timeout=30,
            )
            matched = (
                sorted(result.stdout.splitlines()) == sorted(case["expected"])
                if "expected" in case
                else case["contains"] in result.stdout
            )
            ok = result.returncode == 0 and matched
            reproduced = result.returncode != 0 and case["failure"] in result.stderr
            print(
                case["task"],
                "PASS" if ok else "historical failure" if reproduced else "unexpected outcome",
            )
            if mode == "before" and not reproduced:
                raise SystemExit("Failure signature changed")
            score += ok
        print(f"{score}/{len(CASES)} successful actions")
        if mode != "before" and score != len(CASES):
            raise SystemExit(1)


if __name__ == "__main__":
    main()
