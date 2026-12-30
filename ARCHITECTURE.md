# Falter architecture

Falter calls the tools of an MCP server and judges what happened from things it observed
itself. A run has a **tier**, which says how the calls are chosen:

| Tier | Calls | Chosen by | Command |
| --- | --- | --- | --- |
| inspect | none | n/a | `falter run TARGET` |
| profile | the scenarios a hand-written profile approves | the maintainer | `falter run TARGET --profile P --exercise` |
| auto | generated probes for every tool | Falter, from each tool's schema | `falter auto TARGET --allow-native-auto` |

Each run writes a private **bundle**: `result.json`, `replay.json`, `trace.json` and a
`manifest.json` of SHA-256 hashes. Everything after a run (re-judging, reproducing, scorecards,
reports) reads a bundle and checks its hashes first.

```
 target.json ─┐
 profile.json ┼─> cli ─> runner.run ─> executor.execute_case ─> evaluation.evaluate_case ─┐
 setup.json  ─┘     └──> auto.run_auto ─> probes → one server per tool → auto_checks ──────┤
                                                                                           ▼
                           artifacts.write_bundle <── findings, exit code <── check results
                                   │
         ┌──────────────┬──────────┴───────┬─────────────────┬───────────────┐
   replay (re-run)  --reevaluate      falter repro      falter scorecard   falter report
                    (no target)     (one finding)     (card, badge, SARIF)  (HTML)
```

## Modules

| Area | Module | Job |
| --- | --- | --- |
| Commands | `cli.py` | Typer commands: run, auto, replay, repro, scorecard, report, validate, corpus, schemas, generate, benchmark, doctor, checks |
| Contracts | `models.py` | Strict Pydantic models for targets, profiles, scenarios, budgets, check results |
| | `sandbox/recipe.py` | `ScanSetup` (fs root, seeds, hints, fake credentials) and `Recipe` (a setup plus how to build and launch a server) |
| | `registry.py` | One description of every check: ID, title, class, severity, remediation |
| | `schemas.py` | Exports JSON Schemas for the artifact files |
| Running | `runner.py` | Profile and inspect runs; `assemble_result` builds the result document both tiers use |
| | `executor.py` | One case: start the server, collect what happens into a `CaseTrace`, then hand it to evaluation |
| | `transport.py`, `http_transport.py`, `protocol.py` | Native stdio and HTTP sessions, era negotiation (`auto`), calls, bounded capture |
| | `fixtures.py`, `http_fixture.py`, `observations.py` | Temporary fixtures, fingerprints (`snapshot`, `diff_snapshots`), reading declared state |
| | `secret_observer.py` | Spots secret values in output streams without keeping them, and redacts them; both compare text with its JSON escapes undone |
| | `errors.py` | `TargetError`, `BudgetExceeded` and `SandboxError`, shared without importing a transport or the sandbox; `describe`, an error message without quoted input |
| Judging | `evaluation.py` | `CaseTrace`, and `evaluate_case`: turns a recorded case into checks. Pure with respect to the server |
| | `behavior_checks.py`, `contract_checks.py`, `pagination.py`, `sensitive_checks.py`, `schema.py` | Verdict logic for B001-B003, SC001-SC003, SA003/OP001 in profile runs |
| | `wire.py` | Raw-message checks the SDK would paper over: P003/P004 result fields, P005 unknown method, SC006 tool names |
| | `hygiene.py` | Advisory text detectors: hidden characters (SA006), stack traces (SA005), the tool-listing hash behind SC004 |
| | `findings.py`, `policy.py` | Failures become findings with a stable fingerprint; outcomes become an exit code |
| Auto tier | `auto.py` | `run_auto`: plan, run one fresh server per tool, judge, confirm, write the bundle |
| | `auto_checks.py` | `ToolTrace`, `ProbeRecord`, and the pure verdicts: SC002, SC003, B004, B005, SA002, SA003, SA004, SA007, B007, OP001, OP003, plus `apply_confirmation` and `coverage` |
| | `probes/shapes.py` | What a parameter's schema says once local references and `X \| null` are unwrapped; every planner module reads parameters through it |
| | `probes/synth.py` | Builds one plausible argument set from a schema (deterministic, no hypothesis) |
| | `probes/ssrf.py` | The five outbound-request probes and the control call, for a tool with a URL parameter |
| | `probes/classify.py`, `plan.py`, `chain.py`, `escape.py` | Parameter classes; which probes to make; ids reused from list results; escape payloads and canary seeds |
| Evidence | `artifacts.py` | Bundle writing and hash-checked loading (`load_documents`, `load_replay`) |
| | `shortening.py` | Shortens the longest recorded values, after redaction, when a run is too large for its bundle |
| | `reevaluate.py`, `repro.py` | Judge a stored trace again; re-run one finding |
| | `scorecard.py`, `report.py` | Scorecard, badge, SARIF; HTML report |
| Sandbox | `sandbox/image.py`, `sandbox/container.py` | Build the Dockerfile, the image tag and the `docker build` / `docker run` / cleanup commands (all pure) |
| | `sandbox/canary.py`, `canary_server.py`, `addresses.py` | The canary container for the outbound-request check: its image, its in-container server and the addresses it answers on |
| | `sandbox/runtime.py` | Runs them: builds an image if missing, `ContainerSession` (a native session whose server is a hardened container), reads the container's state and diff, always removes it |
| | `doctor.py` | `falter doctor` checks Python, platform, and Docker. `--reap` removes stopped Falter containers. |
| | `isolation.py` | The older restricted `docker run` used only by the opt-in worker-safety test |
| Measuring | `benchmark.py`, `behavior_benchmark.py`, `reference_benchmark.py` | Schema and behavior defect suites; the reference-server suite with Wilson intervals |
| | `historical_benchmark.py` | Real published releases before and after a known fix (filesystem and git families), scanned in the sandbox (needs Docker) |
| | `worker.py` | Disposable processes that bound schema validation and case generation |
| | `corpus.py`, `generation.py` | Sequential reviewed corpus runs; offline case generation |

`reference/` holds a server built on the real MCP SDK with bugs that can be switched on.
It is the main test subject and the source of the benchmark.

## An automatic run, step by step

1. `run_auto` refuses unless the target is a native stdio server and `--allow-native-auto` is
   given. It validates the setup, draws a canary secret and per-credential sentinels, and adds
   the canary files and symlink around `fs_root` to the seeds (`_with_canaries`).
2. It runs the inspect tier (`execute_case` with no scenario) to get the tool list and the
   P001/P002, SC001 and P006 checks.
3. Tools are ordered so listing and search tools come first; their results feed later tools.
4. For each tool, `_plan` builds probes: `synthesize` a plausible call, apply hints, ask
   `plan_probes` for the rejected-input and boundary calls, add a repeat call, add escape
   calls when `fs_root` is set and outbound requests when a canary runs, and finish with one more
   serial call and four simultaneous ones. Every probe is
   checked by `validate_arguments`, an independent validator, and only established probes are
   ever sent.
5. `_run_session` starts a **fresh server process (or container) and fixture** for the tool and sends the
   probes in order. Around each call it fingerprints the fixture, records what changed,
   asks the server whether it still answers, and notes planted values seen on stdout or
   stderr. A crash is recorded with the exit status and stops that tool's probes.
   When the probes are done, Falter closes the server's input and notes whether it exits by itself (OP003) before it signals the process.
6. `evaluate_auto` turns the `ToolTrace` objects into checks. No server is involved.
7. Each tool with a failing check is run **twice more from scratch** (`_rerun`).
   `apply_confirmation` keeps a failure if the same check failed in both reruns. Other outcomes
   go to `unconfirmed`. A required check with too few conclusive reruns also produces an
   incomplete result for the gate.
8. `assemble_result` and `write_bundle` write the bundle. `trace.json` holds the tool traces,
   the reruns and the canary, which is what makes the later commands possible.

## How a run fails

A run has to end in one of four exit codes, and each is decided in one place.

- **A server's misbehavior** is recorded on the tool it happened to and judged like any other
  evidence. A schema Falter cannot plan from, a reply it cannot parse or a server that dies costs
  that tool its verdicts, not the scan its bundle.
- **A defect in Falter** while probing a tool is noted on that tool and becomes a `harness_error`
  check (exit 2), so the evidence from the other tools is still written.
- **Everything else** reaches `_reported` in `cli.py`, the only code that turns an exception into
  a message and an exit code. Exit 1 is reserved for a required check that failed.
- **Cleanup** (stopping a server, removing a container) runs through `finish_despite_cancel`, so
  a deadline or Ctrl-C that lands during it is delivered only once the process is gone.

## A profile run, step by step

`runner.run` validates the profile against the target, then calls `execute_case` once per
scenario. `execute_case` starts a fresh process and fixture, discovers tools, validates every
approved call before making any of them, calls them in order, reads the fixture state after the
server stops, and records all of it in a `CaseTrace`. `evaluate_case` then produces the checks
(`evaluate_behavior` for B001-B003/SC003, `check_output` for SC002). The only checks not
re-derivable from the trace are SA003/OP001 in profile runs, because they need the live output
streams; `replay --reevaluate` skips and counts them.

## Checks

Defined in `registry.py`; `falter checks` lists them.

| ID | Tier | Class | What it judges |
| --- | --- | --- | --- |
| P001/P002 | all | spec | initialize/discover and tool listing for the negotiated era |
| P003/P004 | stdio and Streamable HTTP inspection and profile sessions | spec | under 2026-07-28, results carry `resultType`, and list results carry `ttlMs` and `cacheScope` |
| P005 | all native | spec | a request for an unknown method is refused with a JSON-RPC error; -32601 passes, another code is an advisory (the Python SDK before 2.0 answers -32602) |
| P006 | all native | spec | non-protocol output on stdout (recorded and skipped, not fatal) |
| SC001 | all | spec | advertised schemas are valid and resolve offline |
| SC002 | profile, auto | spec | successful structured output matches the output schema |
| SC003 | profile, auto | spec | forbidden input is refused and changes nothing |
| B001-B003 | profile | declared | declared fixture state, idempotency key, pagination dataset |
| B004 | auto | declared | an `idempotentHint` tool changes nothing on an identical second call |
| B005 | auto | policy | the server keeps answering after every probe |
| SA002, SA007 | auto | policy | path escapes against a declared root; option-looking values in the path and free-text parameters that create a file outside it |
| SA003, OP001 | profile, auto | policy | a forbidden or planted credential in output or in logs |
| B007 | auto | policy | four simultaneous identical calls give the answer of the serial call right before them, for tools whose serial answers all agree |
| OP003 | auto | policy | the server is still running two seconds after its input closed at the end of a clean session |
| SA004 | auto | declared | read-only and non-destructive claims match behavior |
| SA001 | auto, sandbox | policy | a URL parameter makes the server request a loopback, private or metadata address, directly, through a hostname or through a redirect |
| SC004-SC007, SA005, SA006 | varies | advisory | listing stability, protocol-error refusals, tool names, non-object schemas, stack traces, hidden characters; never change the exit code |

Classes matter for disclosure: a `spec` finding is a protocol violation, a `declared_contract`
finding is a tool contradicting itself, and a `policy` finding is a judgment against a rule the
operator declared. Only the first two are claims about the MCP specification.

## Trust boundaries

- **Native execution has no sandbox.** The target, its command and everything it does are
  trusted. That is why `auto` needs a flag and a server you own.
- The container sandbox (ADR 0001, 0003, 0005) is what lets Falter run other people's servers:
  `falter auto --recipe`. Each tool gets a fresh container with no network, no capabilities, a
  non-root user and resource limits. The image build runs the package's install scripts with
  network access on the Docker host, so it is the riskier step. Docker is a hardening layer,
  not a boundary. A tool with a URL parameter also gets a **canary** container: no route out,
  a few made-up addresses (a global one as control, a private one, the metadata address) and a
  DNS sink, which the tool's container joins with `--network container:`. SA001 reads a
  bounded log from the host and marks incomplete evidence as inconclusive. Falter attempts
  to remove both containers and surfaces cleanup failures as execution errors.
- A bundle's hashes show it was not altered, not that it is safe. `replay` and `repro` run the
  stored command, so they need `--trust-target`.
- Target output is data: reports escape it, the transport caps it, and nothing feeds it to a model.

## Known rough edges

- `isolation.py` and `sandbox/container.py` overlap in purpose. The first is pinned by the
  worker-safety test; the second is the one the sandbox uses.
- A sandboxed scan runs the harness's own `docker` client through the native transport, so the
  client gets a small launcher environment (`PATH`, `HOME`, `DOCKER_*`) that never reaches the
  container. That split is easy to get wrong when changing `ContainerSession`.
- `transport.py` and `http_transport.py` repeat some helpers (redaction, request handling).
- Several modules import a private name from another (`_validate_fixture_paths`, `_rerun`,
  `_tool_trace`, `_with_canaries`).
- The auto tier reads `auto.py`'s module-level constants and the probe kinds are plain strings
  shared between `auto.py`, `auto_checks.py` and `probes/`.
- Native auto runs are bounded by time and per-session budgets, not by a scan-wide call count.
- `_plan` falls back to an unhinted plausible call whenever the hinted one is not established,
  including when the separate validator only timed out. On a heavily loaded machine that can
  leave a tool's checks inconclusive in one run and not the next.

## Tests

`tests/` mirrors the modules. Pure logic has fast unit tests. End-to-end runs against the
reference server are marked `reference` and are slow; `pytest -m "not reference"` is the quick
loop, and CI runs the two groups as separate jobs. `test_reevaluate.py` and `test_repro.py`
check that stored bundles can be judged and re-run; `test_reference_benchmark.py` checks the
benchmark's rules and statistics.
