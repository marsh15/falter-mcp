# Try Falter independently

Use a fresh checkout on Linux or macOS with Python 3.12 or 3.13 and
[uv](https://docs.astral.sh/uv/). No Docker, credentials or external service
is needed. Start a timer. Record the first unclear step before looking up help.

## Developer trial

Run each block from the same shell. Start in a directory without a falter-mcp checkout.

```sh
git clone https://github.com/marsh15/falter-mcp.git
cd falter-mcp
uv sync --locked
mkdir -p .falter
uv run --locked python examples/configure_demo.py fixed > .falter/fixed.json
uv run --locked falter run .falter/fixed.json --profile examples/profile.json --exercise --output .falter/fixed
```

Expect two checks and exit 0. Now try the second fixture. Exit 1 here is intentional.

```sh
uv run --locked python examples/configure_demo.py broken > .falter/broken.json
uv run --locked falter run .falter/broken.json --profile examples/profile.json --exercise --output .falter/broken
```

```sh
uv run --locked falter report .falter/broken
uv run --locked falter replay .falter/fixed --reevaluate
```

Open `.falter/broken/report.html`. Explain what changed on disk and which
observation supports your answer. Check whether offline review reproduced both
clean checks. Exit 2 means a check was incomplete or setup failed. Record the
diagnostic before retrying with a fresh output directory.

## Maintainer trial

Start with the developer trial. In a disposable test environment, select one
operation on a server you own. Use synthetic data and an isolated fixture.
Native execution starts the server with your permissions. Skip this trial if
you cannot isolate side effects.

1. Write down one expected effect that you can observe independently.
2. Follow the [configuration guide](usage.md) and adapt [the profile](../examples/profile.json).
   Match the target identity, tool allowlist, arguments and expected file.
3. Run the profile locally with your approved test target. Compare the verdict
   with your independent observation. Record setup time and execution time separately.
4. Try the [CI integration](usage.md#corpus-schemas-benchmark-and-action) on a
   private test branch if appropriate. Note whether the summary explains the next action.

## Record feedback

[Open the feedback form](https://github.com/marsh15/falter-mcp/issues/new?template=trial.md)
or keep the answers locally. Public issues are visible to everyone. Never attach
bundles, credentials, private paths or target configuration. Use
[private reporting](../SECURITY.md) for security concerns.
