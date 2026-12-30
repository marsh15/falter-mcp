# Replaying terminal mistakes

Five commands that failed in real agent sessions on this project, each with a version that works. It needs macOS with zsh, Git, uv and a synced checkout, and the system `python3` must not have Jinja2. The runner uses `sandbox-exec`: commands get no network and can write only to a temporary directory.

```sh
python3 evals/agent/run.py before   # every recorded mistake must fail with its recorded message
python3 evals/agent/run.py after    # every corrected command must work
python3 evals/agent/run.py claude   # Claude Code writes the commands itself
python3 evals/agent/run.py guided   # the same, with the repository's AGENTS.md in the prompt
```

`--show` prints each command. The last two use your Claude Code subscription login and are not part of CI. They send only the tasks, `system.txt` and `AGENTS.md`, with tools, user settings and MCP servers turned off.

To try a change, edit `system.txt` or `AGENTS.md` and compare several runs of `claude` and `guided`. To add a case, add an entry to `cases.json` with the task, both commands, the message the old one fails with, and either the exact output lines or a string the output must contain.

## What it shows so far

Claude Haiku 5.5 at medium effort got 24 of 25 commands right without `AGENTS.md` and 25 of 25 with it, over five runs each. That difference is too small to credit to the guidance. The mistakes are real but rare: an unquoted wildcard stopped 204 of about 64,000 shell calls in the sessions examined, so a short run seldom repeats one. `before` and `after` are the dependable part.
