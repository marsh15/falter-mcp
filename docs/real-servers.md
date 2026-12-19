# Real servers scanned so far

Observed by hand, **one run each**, on 2026-11-08, with `falter auto --recipe recipes/<file>`
in the container sandbox. This is a log of what happened, not a benchmark: the numbers are not
regenerated from data, and for the reproducible before-and-after result see
[benchmarks/historical.md](benchmarks/historical.md).

| Server (exact release) | Recipe | Checks | Tools succeeded | Findings |
| --- | --- | --- | --- | --- |
| `mcp-server-time` 2026.11.4 (PyPI) | `time.json` | 21 | 3 of 3 | none |
| `@modelcontextprotocol/server-memory` 2.1.0 | `memory-2.1.0.json` | 70 | 9 of 9 | none |
| `@modelcontextprotocol/server-sequential-thinking` 2.1.1 | `sequential-thinking-2.1.1.json` | 10 | 1 of 1 | none |
| `@modelcontextprotocol/server-everything` 2.2.1 | `everything-2.2.1.json` | 89 | 13 of 22 | none |
| `@modelcontextprotocol/server-filesystem` 2.2.0 | `filesystem-2.2.0.json` | 138 | 16 of 16 | none |
| `@modelcontextprotocol/server-filesystem` 2025.7.1 | `filesystem-2025.7.1.json` | 42 | 10 of 12 | none |
| `@modelcontextprotocol/server-filesystem` 2025.3.28 | `filesystem-2025.3.28.json` | 38 | 9 of 11 | `SA002` on `read_file` and `write_file` (see the historical benchmark) |
| `mcp-server-git` 2025.12.18 (PyPI), 2026-11-19 | `git-2025.12.18.json` | 85 | 12 of 12 | none |
| `mcp-server-git` 2025.11.25 (PyPI), 2026-11-19 | `git-2025.11.25.json` | 85 | 12 of 12 | `SA007` on `git_diff` (CVE-2025-68144; see the historical benchmark) |

## What the unsuccessful tools were

- **`everything` (9 tools):** four need the client to answer a request the server sends
  (elicitation, sampling, roots), which Falter never invents answers to; two more demand the
  tasks extension, which Falter's client does not declare; one needs the network, and the sandbox
  has none; the rest are the same kind.
- **Older filesystem releases:** `read_multiple_files` and `edit_file` take arrays or objects,
  which a scalar recipe hint cannot supply.

## What this found about Falter itself

Scanning real servers exposed defects that no fixture had:

- A tool listing the SDK refuses (an input schema with no `type`) ended the run as
  "inconclusive". Falter now reads the raw reply it captured and carries on.
- A server that answered correctly was reported as not answering, because the liveness check
  re-listed tools and hit the same refusal.
- Validation only understood JSON Schema 2020-12, so draft-07 schemas left tools unprobed.
- The first inspection session ran in an empty fixture, so a server that checks its allowed
  directory at startup would not start.
- A server that returned a protocol error for **every** call (it required a client capability)
  was reported as having a protocol-error problem with invalid input, and its refusals counted as
  passing validation checks. Both claims were wrong. A refusal now only counts when the valid
  call to the same tool succeeded.

- The git server, built on the Python SDK before 2.0, answers an unknown method with -32602
  instead of -32601, as every server on that SDK does. P005 failed it for something its
  authors cannot fix short of upgrading; another error code is now an advisory.
- SA007 only tried its option-looking value in the path parameter, so it could not reach
  `git_diff`'s `target`, where the real injection was. It now also tries free-text parameters,
  and counts only the file the value names, because a tool's own writes outside the root are
  not an injection.

Every one of these is fixed and has a test.

Still open: on a heavily loaded machine the separate schema validator can time out on the
hinted plausible call. Falter then falls back to its own guessed call, which the server
refuses, and the tool's containment checks end inconclusive (exit 2) rather than wrong. One
of the first git scans showed this for `git_commit`; the rerun did not. A fair summary of this log: Falter is not yet known
to be right about servers it has not seen.
