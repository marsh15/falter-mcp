"""Replay terminal mistakes that agents made here, or have Claude Code attempt the same tasks."""

import argparse
import json
import os
import subprocess
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
CASES = json.loads((HERE / "cases.json").read_text())
# Commands may be written by a model, so they get no network and write only to a scratch directory.
SANDBOX = """(version 1)(allow default)(deny network*)(deny file-write*)
(allow file-write* (literal "/dev/null") (subpath "{scratch}"))"""


def ask_claude(guided, scratch):
    """Commands written by Claude Code, using the subscription login and no tools."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ANTHROPIC_", "CLAUDE"))}
    auth = json.loads(subprocess.check_output(["claude", "auth", "status"], env=env, cwd=scratch))
    if auth.get("authMethod") != "claude.ai":
        raise SystemExit("Log in to Claude Code with a subscription first")
    prompt = json.dumps([case["task"] for case in CASES], indent=1)
    if guided:
        prompt = (ROOT / "AGENTS.md").read_text() + "\n" + prompt
    options = ["--model", "claude-haiku-5-5", "--effort", "medium", "--tools", ""]
    options += ["--no-session-persistence", "--setting-sources", "project"]
    options += ["--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}']
    options += ["--system-prompt", (HERE / "system.txt").read_text()]
    raw = subprocess.check_output(
        ["claude", "-p", *options, prompt],
        env=env,
        cwd=scratch,
        text=True,
        timeout=120,
        stdin=subprocess.DEVNULL,
    )
    commands = json.loads(raw.strip().removeprefix("```json").removesuffix("```"))
    if len(commands) != len(CASES) or not all(isinstance(c, str) for c in commands):
        raise ValueError("Expected one command per case")
    return commands


def attempt(case, command, scratch):
    """Run one command and say whether it worked, failed the old way, or failed differently."""
    try:
        result = subprocess.run(
            ["sandbox-exec", "-p", SANDBOX.format(scratch=scratch), "zsh", "-f", "-c", command],
            cwd={"scratch": scratch / "notes", "project": ROOT}[case["cwd"]],
            env={
                "PATH": "/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin",
                "PYTHONNOUSERSITE": "1",
                "TMPDIR": str(scratch),
                # Let `uv run` use the synced environment without the network or the real cache.
                "UV_CACHE_DIR": str(scratch / "uv"),
                "UV_NO_SYNC": "1",
                "UV_OFFLINE": "1",
            },
            capture_output=True,
            text=True,
            timeout=60,
        )
    except subprocess.TimeoutExpired:
        return "other failure"
    lines = sorted(line.removeprefix("./") for line in result.stdout.splitlines())
    if "expected" in case:
        right = lines == sorted(case["expected"])
    else:
        right = case["contains"] in result.stdout
    if result.returncode == 0 and right:
        return "PASS"
    same = case["failure"].split(":")[0] in result.stderr
    if not same and result.stderr:
        print(result.stderr.strip().splitlines()[-1])
    return "historical failure" if same else "other failure"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["before", "after", "claude", "guided"])
    parser.add_argument("--show", action="store_true", help="print each command")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as directory:
        scratch = Path(directory).resolve()
        (scratch / "notes").mkdir()
        for name in ("release.md", "release.py", "ignore.txt"):
            (scratch / "notes" / name).write_text("publish_pypi\nredact\n")
        if args.mode in ("claude", "guided"):
            commands = ask_claude(args.mode == "guided", scratch)
        else:
            commands = [case[args.mode] for case in CASES]
        outcomes = []
        for case, command in zip(CASES, commands, strict=True):
            outcomes.append(attempt(case, command, scratch))
            print(f"{outcomes[-1]}: {case['task']}" + (f"\n    {command}" if args.show else ""))
    wanted = "historical failure" if args.mode == "before" else "PASS"
    print(f"{outcomes.count('PASS')}/{len(CASES)} commands worked")
    raise SystemExit(0 if set(outcomes) == {wanted} else 1)


if __name__ == "__main__":
    main()
