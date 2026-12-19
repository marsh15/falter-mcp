# M0: real-server smoke test (inspect tier)

Run on 2026-11-05. Falter was run against three real servers from
`modelcontextprotocol/servers`, using the inspect tier only (no tool calls).
Each server ran inside a throwaway Docker container, built from an empty
context: `--network none`, `--cap-drop ALL`, `no-new-privileges`, 512 MB memory,
256 pids, `--rm`. The npm and pip installs ran inside the build container.

| Server | Version | Tools | Checks | Result |
| --- | --- | --- | --- | --- |
| `@modelcontextprotocol/server-everything` | 2.2.1 | 16 | P001/P002 + 18 SC001 | all pass, exit 0 |
| `@modelcontextprotocol/server-filesystem` | 2.2.0 | 16 | P001/P002 + 32 SC001 | all pass, exit 0 |
| `mcp-server-time` (Python) | 2026.11.4 | 3 | P001/P002 + 6 SC001 | all pass, exit 0 |

The time server also passed when run under revision `2026-07-28`. It ships
`mcp` 2.3.0, the same SDK version Falter uses, so this pairing says little
about other SDKs.

## Anomalies

- No false positives and no incomplete checks on these three servers.
- The container settings were supplied by the target command. Current Falter labels
  this mode as operator-managed isolation.
- The filesystem and everything servers are Node.js. The time server is the
  only Python one. No TypeScript-SDK difference showed up at inspect level.

## What this does not show

- These inspection runs made zero tool calls. Behavioral results are recorded in
  the [historical benchmark](../benchmarks/historical.md).
- Three well-maintained reference servers are the easy case. Third-party
  servers will test the transport tolerance harder (banners on stdout, slow
  start, noisy stderr).
- `docker diff` and stdio attach on macOS were not exercised.

## How to repeat

Build one image per server with a Dockerfile that runs the package install,
then point a target's `command` at `docker run -i --rm ...` with an absolute
path to `docker`, and run `falter run <target> --output <new dir>`.
