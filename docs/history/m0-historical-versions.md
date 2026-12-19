# M0: historical version availability

Checked 2026-11-05 against the npm and PyPI registries, then a build check
inside throwaway containers (empty build context, install runs in the
container).

| Package | Registry | Versions still published | Yanked |
| --- | --- | --- | --- |
| `@modelcontextprotocol/server-filesystem` | npm | 0.2.0 to 0.6.2, 2025.1.14 to 2026.8.31 (24 total) | none seen |
| `mcp-server-git` | PyPI | 0.2.0 to 2026.11.4 (23 total) | none seen |
| `mcp-server-fetch` | PyPI | 2025.1.14 to 2026.11.4 (12 total) | none seen |

This note records the initial registry and installation survey. The
[historical benchmark](../benchmarks/historical.md) contains the final version selection.

## Build check

| Version | Result |
| --- | --- |
| `server-filesystem` 2025.3.28 | installs in `node:22-slim`; package reports 2025.3.28 |
| `server-filesystem` 2025.7.1 | installs in `node:22-slim` |
| `mcp-server-git` 2025.9.25 | **not tested**: the Docker VM disk was full (`No space left on device`) |

The installs were not started or called. Only installation was checked.

## Follow-up (2026-11-19)

The advisories have since been read. The filesystem issues were fixed in `2025.7.1`, which the
[historical benchmark](../benchmarks/historical.md) uses as its first fixed release. For git,
GHSA-9xwc-hfwc-8w59 (CVE-2025-68144, argument injection in `git_diff` and `git_checkout`) is
fixed in `2025.12.18`, so `2025.11.25` is affected; both now build (with `git` installed from
the base image and the `mcp` version of their time pinned) and are cases in the benchmark.
CVE-2025-68143 concerned the `git_init` tool, which `2025.9.25` removed, and CVE-2025-68145
(the `--repository` restriction not applied to `repo_path`) is not something Falter's path
escapes can show, because they point at plain files that git refuses anyway; see
[LIMITS.md](../../LIMITS.md). The fetch SSRF advisory is still unmatched to a package.
