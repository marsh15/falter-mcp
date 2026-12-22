# Changelog

## 0.1.2 · 2026-12-22

- **B005** no longer blames a sandboxed server that was killed with SIGKILL when Docker omits
  the memory-limit flag. The result is inconclusive because the cause is unknown.

### Hostile or broken servers
- One tool with a malformed schema, or a listed tool without a name, no longer ends the scan with
  a traceback and exit 1. The tool is reported and the bundle is written.
- A server that ignores SIGTERM is killed even when a scenario deadline or Ctrl-C arrives while
  Falter is stopping it. It could be left running before.
- A container that Docker was still creating when Falter gave up on the start is removed. It could
  be left behind, reported as gone.
- A flood of blank lines on stdout no longer stalls Falter for seconds, past its own deadlines.
- A reply that arrives together with the end of the server's output is kept.
- Deeply nested JSON and very large `ttlMs` values are judged or refused instead of crashing.
- The HTTP fixture records requests whose method it does not support. They were invisible.

### Verdicts
- The schema time limit no longer includes starting the validation process. On a busy host the
  start alone could use up the limit, so sound schemas came out as "Schema inspection deadline
  exceeded" and the run exited 2. `generate` had the same fault.
- **SA001**, **SA002** and **SA007** fail on a proven leak even when the control call failed or
  later evidence was lost. They were inconclusive.
- **OP003** and the non-destructive half of **SA004** can now be settled as not reproduced, by a
  confirmation rerun or by `repro`. They were always inconclusive.
- **SA004** reports a pass for a `destructiveHint: false` tool that deleted no seeded file.
- **SC006** flags a tool name that ends in a newline.
- A tool call cut short by a deadline still appears in the recorded trace.

### Commands
- Exit 1 now always means a required check failed. An unexpected failure inside Falter prints a
  traceback and exits 2; bundles of the wrong shape are reported as errors.
- `run` and `auto` refuse an unwritable output location, or a configuration containing a literal
  secret, before starting the server instead of after the whole run.
- The recorded controller identity covers all of Falter's source, including the probe and sandbox
  modules, so it differs from 0.1.1 for the same behavior.

## 0.1.1 · 2026-12-20

- Use public repository links and a standalone package description for Python installers.
- Add a self-service trial, feedback template and manual release workflow.
- Runtime behavior is unchanged.

## 0.1.0 · 2026-12-17

### Checks
- **SA001** fails a tool whose URL parameter reaches a loopback, private or cloud-metadata
  address, directly, through a hostname, or through a redirect. It needs the container sandbox.
- **B007** fails a tool whose answer changes when four identical calls are made at once, if
  the same call repeated one at a time gives a stable answer. Confirmed by two reruns.
- **P005** fails a native stdio server that answers a request for an unknown method with a
  success result or a malformed reply. Another error code than -32601 is only an advisory,
  because the Python SDK before 2.0 answers -32602 itself. Part of every run's inspection step.
- **SA007** also sends its option-looking value through up to four free-text parameters besides
  the path, and counts only the file the value names, so a tool's own writes outside the root
  are not mistaken for an injection. It found CVE-2025-68144 in `mcp-server-git` 2025.11.25.
- **OP003** fails a server that is still running two seconds after its input closed at the end
  of a clean session. Low severity, and a policy check rather than a spec requirement.
- Advisories that never change the exit code: SC004 (tool list differs between instances),
  SC005 (a refusal came back as a protocol error), SC006 (tool names against the spec's
  guidance), SC007 (non-object input schemas), SA005 (stack traces in errors), SA006 (hidden
  characters).
- P003 and P004 check the 2026-07-28 revision's required result fields from the raw messages.
- SC003 and SC005 count a refusal only when the valid call to the same tool worked, so a tool
  that refuses everything no longer passes for rejecting bad input.

### Security hardening
- Terminal output escapes control and invisible formatting characters from servers and bundles.
- SA001 is inconclusive, not a pass, when only the control address was tried, and fails on a
  forbidden request even when the control was not fetched.
- SA002 and SA007 judge every sent escape attempt, answered or not, keep changes outside the root
  ahead of the change-list limit, and are inconclusive when a change list is missing or cut.
- A confirmation rerun whose container could not be removed now keeps the scan incomplete.
- Fixture seeds are created without following symlinks, which a case-insensitive filesystem
  could otherwise route outside the fixture.
- Untrusted schemas, evidence and output are bounded: float string bounds, total synthesis size,
  linear stack-trace patterns, report diff work and repeated messages, docker command output,
  probe planning after the scan deadline, and the budgets a bundle can ask re-evaluation for.
- Sandbox runs blank the Docker client's proxy variables and remove anonymous volumes; the
  canary log directory stays private; recipes need full npm versions and reject option-like
  names and trailing newlines.
- Sentinel detection and redaction also match `\/` and upper-case `\uXXXX` spellings.

### Container sandbox
- `falter auto --recipe` builds a pinned server image and runs each tool in a fresh container
  with no network, no capabilities, a non-root user, resource limits and only the scan's
  directory mounted.
- A tool with a URL parameter also gets a canary container: no route out, a few made-up
  addresses, a DNS sink and a request log the host reads.
- Recipes for the time, filesystem, git, memory, sequential-thinking and everything servers.
- A recipe can name Debian packages the server needs (`apt`) and exact dependency pins for a
  pip source (`pins`), so an old release builds with the libraries of its own time.
- A container the memory limit kills is reported as inconclusive, not as a server defect.

### Evidence and tooling
- `falter report` renders the run as an inspection record. A gate stamp and run fields lead,
  each finding is a report with requirement against result and the differing value marked,
  and checks are numbered rows, problems first, with outcome filters and their raw evidence.
  Automatic scans add tool coverage and unconfirmed observations. The page states whether the
  bundle was verified against its manifest. It stays script-free, follows the system light or
  dark theme, and prints with every evidence block expanded.
- Result redaction preserves artifact fields and verdicts. Offline evaluation preserves recorded
  fixture read failures, and inspection findings point to their stored evidence.
- Modern Streamable HTTP runs check raw result fields in JSON and event-stream responses. Stdio
  tool errors are correlated by request ID, and native arguments are checked again after binding.
- Lost or truncated canary observations are incomplete. Failed Docker cleanup is surfaced, and
  `doctor --reap` removes only stopped containers.
- Automatic scans report incomplete observations and inconclusive confirmation reruns in the CI
  gate and retain credential observations through shutdown. Tools beyond the probe limit remain
  visible in coverage.
- Fixture snapshots open each directory without following symlinks. Docker scratch mounts match
  the runtime user, and `falter doctor` accepts Python 3.13.
- Scorecard exports validate the stored result against the v1 schema, and bundle readers
  enforce the same aggregate byte limit as writers.
- HTML reports verify available bundle hashes. Scorecard export rejects conflicting output
  paths and reports malformed data as a CLI error.
- The maintainer Action rejects a reused run directory and fails when summary export fails
  after a clean run. CI smoke-tests the installed wheel from outside the checkout.
- `falter repro` exits 2 when its check is incomplete or missing, even if calls were sent;
  only a passing check exits 0. Scan summaries show incomplete counts, and SARIF retains
  check counts, coverage and unconfirmed counts alongside findings.
- Stable finding fingerprints; `falter repro` re-runs one finding in a fresh process or
  container; `falter replay --reevaluate` judges a stored run again without starting its target.
- Scorecard, badge and SARIF output. There is no single score.
- Failures are confirmed by two fresh reruns before they count; the rest are listed as
  unconfirmed.
- A reference server built on the real SDK with 26 switchable bugs, and a benchmark with
  Wilson intervals (78 of 78 bug runs detected, clean server clean in 6 of 6). A second
  benchmark scans real releases before and after a known fix: `@modelcontextprotocol/server-filesystem`
  (path containment) and `mcp-server-git` (argument injection).
- Schemas are judged by the dialect they declare (2020-12, 2019-09, draft-07, 06 and 04).
- Servers whose tool listing the SDK refuses are still scanned from the raw listing.

### Earlier
- Python 3.13 is supported alongside 3.12; the quick test suite runs on both in CI.
- Profile runs with hand-written scenarios, stdio and Streamable HTTP, both protocol eras.
- Bounded, hash-verified run bundles; safe HTML reports; offline schema inspection.
- A GitHub Action for maintainers.
