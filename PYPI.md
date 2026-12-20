# Falter

Falter checks whether a Model Context Protocol (MCP) server did what its tools
reported. For example, the [sample report](https://marsh15.github.io/falter-mcp/sample-report.html)
shows a file writer that returned success but saved the wrong text.

Use Python 3.12 or 3.13 on Linux or macOS. In an activated virtual environment, run
`python -m pip install falter`, then `falter --help`.

## Try the file-writer example

Download the [examples from the repository](https://github.com/marsh15/falter-mcp/tree/main/examples)
by cloning the repository. The wheel contains the CLI. The examples live in the checkout.

```sh
git clone https://github.com/marsh15/falter-mcp.git
cd falter-mcp
mkdir -p .falter
python examples/configure_demo.py fixed > .falter/target.json
falter run .falter/target.json --profile examples/profile.json --exercise --output .falter/demo
falter report .falter/demo
```

Open `.falter/demo/report.html`. The fixed demo runs two checks and exits with
code 0. Use a fresh output directory for each run. Exit code 1 means a required
check failed. Code 2 means an incomplete check, configuration error or harness failure.

Native execution starts the target with your permissions. Use only trusted targets
and keep evidence bundles private. Read the [execution limits](https://github.com/marsh15/falter-mcp/blob/main/LIMITS.md)
and [usage guide](https://github.com/marsh15/falter-mcp/blob/main/docs/usage.md).
