# Falter

[![CI](https://github.com/marsh15/falter-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/marsh15/falter-mcp/actions/workflows/ci.yml)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)
[![Python 3.12–3.13](https://img.shields.io/badge/python-3.12%20%7C%203.13-blue)](pyproject.toml)

Falter is a behavioral regression tester for Model Context Protocol (MCP) servers.
A tool can return success while leaving the wrong file or record behind. Falter checks
protocol replies against independent observations of fixture state and process behavior,
then saves a private evidence bundle for review and replay.

The recorded historical benchmark detected **CVE-2025-68144** in
`mcp-server-git` 2025.11.25. The recorded SDK benchmark detected **78 of 78 seeded-defect runs**
(26 cases over 23 different defects) and reported zero findings in six clean control runs.

[Historical benchmark](docs/benchmarks/historical.md) · [SDK benchmark](BENCHMARKS.md) ·
[Live sample report](https://marsh15.github.io/falter-mcp/sample-report.html) · [Download HTML](docs/sample-report.html) · [Portfolio case study](docs/case-study.md)

![Falter inspection report for a fixture that returned success but did not write the expected file contents](docs/media/report.png)

## Install the CLI

Download the wheel from [Falter 0.1.2](https://github.com/marsh15/falter-mcp/releases/tag/v0.1.2).
From the download directory, install it in an isolated environment on Linux or macOS.

```sh
uv tool install --python 3.13 ./falter-0.1.2-py3-none-any.whl
falter --help
```

The wheel contains the CLI. For the demo files and recipes, use the checkout below
or unpack the release source archive. The quickstart uses its own environment, so
you can skip the wheel installation.

[Try the independent developer or maintainer trial](docs/trial.md)

## Quickstart

From a checkout on Linux or macOS, use Python 3.12 or 3.13 and [uv](https://docs.astral.sh/uv/).
The bundled file-writer example uses a temporary fixture and needs no credentials or Docker.

```sh
git clone --branch v0.1.2 https://github.com/marsh15/falter-mcp.git
cd falter-mcp
uv sync --locked
mkdir -p .falter
uv run --locked python examples/configure_demo.py fixed > .falter/target.json
uv run --locked falter run .falter/target.json \
  --profile examples/profile.json --exercise --output .falter/demo
uv run --locked falter scorecard .falter/demo --output .falter/demo-card.json \
  --badge .falter/demo-badge.json --sarif .falter/demo.sarif
uv run --locked falter report .falter/demo
```

Expect `Checks: 2; CI exit: 0`. Open `.falter/demo/report.html` locally.
To review the stored checks without starting the server again, run
`uv run --locked falter replay .falter/demo --reevaluate`.

The profile checks the on-disk file and the tool's structured response. The clean example exits
`0`. Generate the target with `broken` in place of `fixed` and choose a fresh output directory
to see a fixture regression exit `1`. Output directories and export files must be new on
each run.

## Execution modes

| Mode | What runs | Command |
| --- | --- | --- |
| Inspect | Starts or connects to a maintainer-owned server and checks discovery and advertised schemas. | `falter run TARGET` |
| Profile | Runs explicitly approved calls and checks declared postconditions. Supports native stdio and operator-managed Streamable HTTP. | `falter run TARGET --profile PROFILE --exercise` |
| Automatic, native | Generates calls for a maintainer-owned stdio server. An optional setup supplies fixture seeds and hints. | `falter auto TARGET --allow-native-auto` |
| Automatic, Docker | Builds or reuses a recipe image and uses fresh stdio containers with restricted networking and resource limits. | `falter auto --recipe RECIPE` |

Commands in the tables use the `falter` entry point. Prefix them with `uv run --locked` when
running from a checkout. Falter supports protocol revisions `2025-11-25` and `2026-07-28`, with
automatic negotiation available. The [usage reference](docs/usage.md#supported-execution)
covers transport and configuration details.

Starting a native target executes its code with your OS permissions, including during inspection.
Use Docker recipes on a disposable worker when evaluating third-party servers. Image builds may
run package installation scripts with network access. See [execution limits](LIMITS.md) and
[security guidance](SECURITY.md).

## Architecture

![Falter architecture showing run inputs, execution and fixture observation, verdicts, and private bundle consumers](docs/architecture.svg)

[Editable Excalidraw source](docs/architecture.excalidraw) ·
[Module details and trust boundaries](ARCHITECTURE.md) · [Design decisions](docs/adr/)

1. The CLI loads a target and an optional profile, setup, or recipe. Profile runs preflight the
   approved calls. Automatic runs plan and independently validate generated inputs from tool schemas.
2. The executor captures protocol replies, fixture observations, and process signals in a trace.
   The evaluators use that evidence to decide verdicts. Automatic tool failures eligible for
   confirmation are checked in two fresh sessions before becoming findings.
3. Falter writes `result.json`, `replay.json`, `trace.json`, and a SHA-256 `manifest.json`.
   Reports, scorecards, and trace re-evaluation run offline. Strict replay and single-finding
   reproduction use the stored target and require `--trust-target`.

| Path | Contents |
| --- | --- |
| [`src/falter/`](src/falter/) | CLI, execution, transport, validation, verdicts, and artifacts |
| [`src/falter/probes/`](src/falter/probes/) · [`src/falter/sandbox/`](src/falter/sandbox/) | Automatic case planning and Docker execution |
| [`examples/`](examples/) · [`reference/`](reference/) | Demo profiles and the SDK reference server |
| [`recipes/`](recipes/) · [`tests/`](tests/) | Pinned server recipes and the test suite |
| [`docs/`](docs/) · [`.github/actions/falter/`](.github/actions/falter/) | Usage, benchmarks, design decisions, and the reusable CI Action |

## Results and commands

The CLI exits `0` when the selected gate passes, `1` on a required failure, and `2` on
required incomplete checks, configuration errors, or harness failures. An interrupt exits
`130`. Read a finding count alongside tool coverage, incomplete checks, and unconfirmed
observations. Coverage depends on available fixtures and inputs the tester can validate.

| Command | Purpose |
| --- | --- |
| `falter checks` | List implemented checks. |
| `falter validate FILE --kind profile` | Validate a config offline. Other kinds are `target`, `setup`, `recipe`, and `corpus`. |
| `falter report BUNDLE` | Render a standalone HTML report. |
| `falter scorecard BUNDLE --output CARD` | Export findings and coverage. Optional `--badge` and `--sarif` add CI-friendly exports. |
| `falter replay BUNDLE --reevaluate` | Recompute verdicts from stored evidence offline. |
| `falter replay BUNDLE --trust-target` | Re-run an inspection or profile in fresh client and fixture contexts. |
| `falter repro BUNDLE FINGERPRINT --trust-target` | Re-run a supported automatic tool finding. |
| `falter doctor` | Check local prerequisites and Docker status. |

See the [usage reference](docs/usage.md) for schemas, offline generation, corpora, benchmarks,
and the [GitHub Action](docs/usage.md#corpus-schemas-benchmark-and-action). Review private
artifacts before sharing them. Bundle hashes verify file integrity.

## Contributing

Run `uv run --locked pytest -m "not reference"` for the quick development suite. See
[CONTRIBUTING.md](CONTRIBUTING.md) for the full checks and guidance on adding tests and
profiles. See [CHANGELOG.md](CHANGELOG.md) for recent changes.

Falter is released under the [Apache-2.0 license](LICENSE). See [NOTICE](NOTICE).
