# Replaying terminal mistakes

Use a trusted checkout on macOS with zsh, Homebrew Python, Git, uv and a synced project. Run `uv sync --locked --group dev` first. The negative controls assume that the system Python lacks Jinja2 and GNU timeout is absent. These commands run from the repository root.

```sh
python3 evals/agent/run.py before
python3 evals/agent/run.py after
```

The first command succeeds only if every old action fails with its recorded diagnostic. The second checks corrected actions against the expected output. The searches use temporary files with decoys. The project cases use the checked-out package, test paths and version. A change to those inputs may require updating the corresponding fixture.

## Optional live comparison

The following commands use Claude Code directly and consume subscription capacity. They require a Claude Pro login. Neither is part of CI.

```sh
python3 evals/agent/run.py claude
python3 evals/agent/run.py guided
```

Each invocation asks Haiku 5.5 at medium effort to pick one of two actions per task. Only the task, options and local instruction fixtures are sent. The runner disables model tools and executes only reviewed choices by index. Review changes to `cases.json` as executable code. Never paste credentials, raw session logs or private settings into fixtures.

Edit `system.txt` for the system prompt. The runner combines the small project, Claude and skill instruction fixtures explicitly. Guided mode adds `guidance.md`. These fixtures model the relevant decisions without copying personal configuration. To add a case, specify the working directory, two commands, diagnostic substring and either exact output lines or a required substring. Compare multiple runs and keep unseen tasks for future validation. This measures action selection with fixed options. It cannot establish how often an unrestricted agent would invent the same command.
