# Falter usage reference

This is the full reference. For an introduction see the [README](../README.md).

Falter is a maintainer CLI for evidence-driven MCP regression tests. It inspects
server contracts, runs explicitly approved scenarios against fresh controlled
fixtures, and records findings with independently observed evidence and replay inputs.

It runs locally and in CI without a hosted service, production credentials, or an
LLM in the decision path. Reports and run artifacts stay private by default.

See [CONTRIBUTING.md](../CONTRIBUTING.md) for development and profile admission guidance,
and [SECURITY.md](../SECURITY.md) for private reporting and execution boundaries.

## Install and try it

Use Python 3.12 or 3.13 and [uv](https://docs.astral.sh/uv/) from this checkout:

```sh
uv sync --locked
uv run falter --version
mkdir -p .falter
uv run python examples/configure_demo.py fixed > .falter/fixed-target.json
uv run python examples/configure_demo.py broken > .falter/broken-target.json
uv run falter validate .falter/fixed-target.json
uv run falter validate examples/profile.json --kind profile
```

Inspect without tool calls:

```sh
uv run falter run .falter/fixed-target.json --output .falter/inspection
```

Run the clean control; its file and structured-output checks pass:

```sh
uv run falter run .falter/fixed-target.json \
  --profile examples/profile.json --exercise --output .falter/fixed
```

Run the deliberate file-corruption defect; this returns **1**:

```sh
uv run falter run .falter/broken-target.json \
  --profile examples/profile.json --exercise --output .falter/broken
uv run falter report .falter/broken
uv run falter replay .falter/broken --trust-target --output .falter/replayed
```

An output-only defect writes the right file but returns an invalid byte count:

```sh
uv run python examples/configure_demo.py invalid-output > .falter/output-target.json
uv run falter run .falter/output-target.json \
  --profile examples/profile.json --exercise --output .falter/output-defect
```

Every output directory and HTML file must be new. Choose another name when repeating
commands. `--profile` and `--exercise` must be supplied together. Starting a stdio
server executes its code even during inspection.

## Supported execution

| Transport | 2025-11-25 | 2026-07-28 |
| --- | --- | --- |
| Trusted native stdio | Initialize/initialized lifecycle | Discovery and per-request metadata |
| Operator-owned Streamable HTTP endpoint | Legacy lifecycle and HTTP framing | Discovery, request metadata and routing headers |

The acceptance matrix uses controlled local servers on Linux and macOS. Requested
revisions are not silently changed after failures. Set `protocol_revision` to `auto` (or
pass `--era auto`) to let the server choose: Falter probes `server/discover`, falls back
to the older `initialize` handshake, and records the era it got in `negotiated_revisions`.
A pinned revision still fails if the server speaks another one. The SDK handles ordinary protocol
operations; independent schema checks run outside the controller in interruptible workers.
This is selected behavioral coverage, not full MCP conformance certification.

Native and endpoint modes provide **no hostile-code sandbox**. Targets must explicitly
set `maintainer_owned: true`. Native commands are argument arrays with absolute
executable paths; no shell command is constructed from target metadata. Each native
scenario gets a fresh process. An endpoint is operator-managed and is not restarted
or reset by Falter; replay creates fresh client contexts and controlled fixtures.

HTTP configuration uses `transport: "streamable_http"`, `execution: "endpoint"`, and
`url` instead of a command. HTTPS is supported with default certificate verification;
cleartext HTTP is limited to loopback. Requests stay pinned to the configured URL.
Redirects, ambient proxy settings, and compressed responses are refused. Unsupported
compression produces an incomplete run, rather than an alleged server defect.

`env` maps native child variable names to operator environment variable names.
`headers` does the same for HTTP header names. For example:

```json
{"headers": {"Authorization": "FALTER_HTTP_AUTH"}}
```

The environment contains the value; artifacts retain only the reference. Unmapped
host variables are not forwarded to native targets. `FALTER_FIXTURE` is reserved for
the temporary filesystem root. Use synthetic credentials in controlled tests.
Forwarded values and their JSON-escaped forms are redacted from ordinary evidence;
this is not a general secret detector or an obfuscation-resistant DLP system.

Modern multi-round calls accept only explicit `scenario.continuations` input-response
maps. Falter checks response IDs/types and echoes request state as data. It never
invokes a model, opens an elicitation URL, or invents a response. Missing or exhausted
continuations remain incomplete; `budgets.mrtr_rounds` defaults to five and can be zero.

## Profiles and independent fixtures

A profile pins a target identity, profile version, tool allowlist, concrete arguments,
and required/optional scenarios. Tool annotations never authorize execution.
Supported bindings are entire values, including inside nested argument objects:

| Binding | Value |
| --- | --- |
| `${fixture}` | Fresh temporary filesystem root |
| `${fixture_http}` | Fresh controlled HTTP backend origin |
| `${env:NAME}` | A source explicitly referenced by the target's `env` or `headers` mapping |

Each scenario needs an independent oracle: `expected_files`, `expected_json_files`,
or `expected_requests`. File expectations can use `null` to assert absence. JSON
expectations compare parsed values and require the file to exist. Malformed JSON
fails the postcondition, and booleans remain distinct from numbers. File observations
reject traversal, symlinks, special files, oversized reads, and invalid text.
HTTP fixture routes are fixed profile data; the observer records method, path, and
body independently of the tested tool's response. Every scenario resets its fixtures.

A scenario can declare up to 31 `follow_up_calls` after its initial call. Each has a
unique `id`, an allowlisted `tool`, concrete `arguments`, and optional `continuations`:

```json
{
  "id": "overwrite-file",
  "tool": "write_file",
  "arguments": {"path": "note.txt", "content": "first"},
  "follow_up_calls": [
    {"id": "overwrite", "tool": "write_file",
     "arguments": {"path": "note.txt", "content": "second"}}
  ],
  "expected_files": {"note.txt": "second"}
}
```

All calls share one protocol session and fixture, in declared order. Falter discovers
every tool and independently validates every input before the first call. Rejection
stops later calls and fails the sequence's operation contract. Transport and budget
failures remain incomplete. Each completed call gets its own output-schema check;
the final fixture postcondition is observed after cleanup. Calls share the scenario,
scan, RPC, and capture budgets. Replay repeats the whole sequence in fresh fixtures.
`initial` is reserved for the first call's evidence ID. Sequences require valid inputs
and independent fixture assertions; they cannot use invalid-input or output-only mode.
No call is retried automatically, and no response can supply arguments for a later call.

`expected_results` optionally maps call IDs (`initial` for the first call) to exact
expected `structuredContent` objects. This checks known business values independently
of schema validity. Missing content fails an expectation, object key order is ignored,
array order matters, and booleans remain distinct from numbers. A profile must still
declare independent fixture assertions; response expectations alone cannot establish
side-effect correctness. These expectations are part of the B001 declared contract,
separate from each call's SC002 protocol check.

An explicit `idempotency_key` selects B002 instead of B001 for a scenario. Its value
names a top-level nonempty string argument containing the operation identity. The
scenario must authorize exactly two calls of the same tool, with identical concrete
arguments and continuation inputs, and declare the expected final fixture state.
Responses may legitimately differ; repeated effects are decided from fixture evidence.
The first operation must succeed and both calls must be observed; otherwise the check
is inconclusive. Both calls must succeed by default. Set `allow_repeat_rejection: true`
only when the declared contract permits rejecting the repeated request without a
second effect. This option requires an explicit idempotency contract.
`examples/idempotency-profile.json` demonstrates one create operation with one stored
effect. Use the fixed state target for the control and `duplicate-effect --kind state`
for the defect. This covers repeated acknowledged calls, not response-loss injection
or automatic write retries. A profile must establish that the target promises this
idempotency contract; repeating an ordinary create operation is not inherently a defect.

An explicit `pagination` contract selects B003. It names the top-level cursor argument,
the structured-result items and next-cursor fields, and the complete ordered
`expected_items` dataset. At least two approved calls must use the same tool and fixed
arguments, changing only distinct literal string cursors. The initial cursor can be
omitted or null. Cursor bindings and response-derived calls are not supported.

Falter checks dataset completeness and order, cursor agreement with the approved next
call, and a null final cursor. Repeated cursors fail. Empty pages and duplicate records
are permitted when they satisfy the declared dataset and cursor contract. The profile
must still assert independent fixture state. A rejected initial page is inconclusive;
transport and budget failures remain incomplete. This is domain pagination for a known
fixture, separate from MCP tool-catalogue pagination, and cannot combine with invalid
inputs, output-only mode, or an idempotency contract.

An explicit `output_only: true` scenario instead requires an applicable successful
output-schema check. It cannot combine fixture postconditions or invalid-input mode.
Missing output contracts cannot turn these scenarios into a passing gate.

Three controlled examples demonstrate different oracles:

| Profile | Tool subset | Independent oracle |
| --- | --- | --- |
| `examples/profile.json` | Write one known file | Exact file contents |
| `examples/state-profile.json` | Create one known record | Semantic JSON state preserving existing records |
| `examples/fetch-profile.json` | Fetch one controlled item | HTTP request method, path, and body |

For example, run the state profile under the modern protocol:

```sh
uv run python examples/configure_demo.py fixed --kind state --revision 2026-07-28 \
  > .falter/state-target.json
uv run falter run .falter/state-target.json \
  --profile examples/state-profile.json --exercise --output .falter/state
```

Use `--kind fetch` with `examples/fetch-profile.json` for the HTTP-backed profile.
These are controlled examples with paired broken modes, not admitted upstream-server
profiles or evidence of findings in third-party projects.

`examples/state-workflow-profile.json` reads seeded state, creates a record, reads it,
updates and rereads it, deletes it, and verifies the seeded record survived. It checks
both exact returned records and the final JSON store. Run it with the state target
above. Generate a `wrong-read --kind state` target to demonstrate a defect that leaves
the store correct and satisfies output schemas while returning incorrect record values.

`examples/pagination-profile.json` lists a seeded four-record store through two pages
and verifies the store remains unchanged. Use a fixed state target for the control.
The `cursor-loop --kind state` and `missing-item --kind state` targets demonstrate
schema-valid pagination defects that fail B003 and reproduce in fresh fixtures.

## Checks and CI policy

`falter checks` lists implemented checks:

- **P001/P002:** revision-specific lifecycle and discovery observations.
- **P006:** non-protocol output on a native server's stdout, such as a startup banner. It is
  reported as a spec violation and the run continues; broken or oversized frames still stop it.
- **P005:** a request for a method no server has (`falter/unknown-method`) is answered with
  JSON-RPC error `-32601`. Native stdio servers only, in the inspect step of every tier. A
  success result, or a reply that is not a well-formed JSON-RPC error, fails. A well-formed
  error with another code is only an advisory, because the Python SDK before 2.0 itself answers
  `-32602` and its users cannot fix that without upgrading; no answer at all is an advisory
  too. The request carries the
  same `_meta` envelope the SDK sends, because the modern revision rejects a bare request
  before it looks at the method.
- **SC001:** bounded offline advertised-schema inspection.
- **SC002:** successful structured output conforms to an advertised schema.
- **SC003:** independently invalid input is rejected without prohibited fixture changes.
- **B001:** declared independently observed fixture postconditions.
- **B002:** declared idempotency with an explicit operation identity and two approved calls.
- **B003:** known dataset completeness, ordered pages, and explicit cursor progression.
- **SA003/OP001:** explicitly forbidden known sensitive sentinels in output or native logs.

Before an ordinary call, input preflight validates the fixture-bound arguments.
Invalid or unverifiable profile inputs are **blocked**, not blamed on the server.
`argument_mode: "invalid"` explicitly opts into negative testing; the arguments must
first be independently proven invalid. Both tool errors and wire-verified JSON-RPC
errors can establish rejection. Side effects are checked independently after cleanup.

SC002 is non-applicable for error results or tools without output schemas, except
when an output-only scenario explicitly requires the contract. Invalid schemas and
unavailable references remain incomplete. All applicable checks inherit their
scenario's required/optional policy.

Sensitive-value policies require explicit `sensitive_sources`, plus
`forbid_secret_output` and/or `forbid_secret_logs`. Only exact referenced sentinels
and their JSON-escaped forms establish these policy violations. Event evidence names
the source and channel without storing its value. Endpoint server logs are not
observable and cannot receive a passing log-redaction verdict.

| Exit | Meaning |
| --- | --- |
| 0 | Required checks passed within the selected scope |
| 1 | Required checks contain confirmed failures |
| 2 | Configuration error, required incomplete checks, or harness failure |
| 130 | Interrupted execution |

Required checks must apply and pass. Unsupported, blocked, inconclusive, and harness
errors cannot silently pass. Incomplete required checks take precedence over failures.
Optional advisories do not block; harness failures remain visible. Results expose
selected scope, actual outcomes, inspected/exercised tools, effective controls,
controller platform, budgets, and usage. Severity and evidence confidence are separate.

## Schema validation and case generation

Validation follows the schema's declared dialect: 2020-12 (the default when `$schema` is
absent), 2019-09, draft-07, draft-06 or draft-04. Real servers emit more than one: pydantic
writes 2020-12 and `zod-to-json-schema` writes draft-07, which the spec shows as a valid
example. A schema is judged by its own dialect's rules (`exclusiveMinimum` differs between
draft-04 and 2020-12), supplied resources must use the same dialect, and any other
`$schema` is unsupported rather than guessed. The registry has no
network retriever. Local fragment references, nested resource scopes, and explicitly
supplied reference resources resolve offline. Unavailable references remain unsupported. `format`
remains an annotation under the default dialect policy. The SDK can reject malformed
tool envelopes before independent checks receive them; such cases retain diagnostics
and remain incomplete rather than acquiring invented findings.

Target configuration can include a `schema_resources` map from absolute HTTP(S) or URN
identifiers to JSON Schema objects or boolean schemas. For example:

```json
{
  "schema_resources": {
    "https://schemas.example.invalid/record": {
      "$defs": {"id": {"type": "string", "minLength": 1}}
    }
  }
}
```

An advertised `$ref` to `https://schemas.example.invalid/record#/$defs/id` resolves
from that map without fetching the URL. Up to 64 resources share the schema byte,
depth, and validation-time budgets. IDs cannot contain fragments, credentials, or
the reserved controller ID. Competing resource IDs or anchors remain inconclusive.
Malformed operator resources do not become server findings. Resources apply to
inspection, input preflight, and output checks, and are retained in integrity-checked
replay configuration. The generator below still deliberately excludes references.

Generate concrete cases without contacting a target:

```sh
uv run falter generate schema.json --valid-count 4 --invalid-count 4 --seed 42 \
  --output .falter/cases.json
```

`--fixed arguments.json` preserves business identifiers and other fixed values.
Generation supports a conservative subset of object/property, type, enum/const,
string-length, numeric, and array constraints. References and composition are not
supported by this generator. Every emitted valid/invalid case is independently
validated, with a recorded reason for invalid cases. Finite domains and unmet counts
remain explicitly incomplete. Concrete inputs are stored; a seed alone is insufficient
reproduction evidence. Generated cases are never automatically dispatched to a server.

## Modern-era checks

When the 2026-07-28 revision is negotiated, over stdio or Streamable HTTP, two spec checks read
the raw results, because the SDK fills in or refuses what a server leaves out:

- **P003**: every `tools/list` and `tools/call` result carries `resultType` (`complete` or
  `input_required`).
- **P004**: every `tools/list` result carries a non-negative `ttlMs` and a `cacheScope` of
  `public` or `private`.

The SDK refuses some malformed replies outright. Falter does not stop there: it falls back to
the raw reply it captured, so a missing field is named and counted as an ordinary failure
(exit 1), not an incomplete run, and the same raw reply lets every other check run. A tool
listing refused this way is also noted as an advisory (SC007). They do not apply to the older
revision. The exact spec wording, and what was not checked, is in
[spec-notes.md](spec-notes.md).

## Automatic tier

`falter auto TARGET --allow-native-auto` needs no profile. It lists the server's tools,
then for each tool starts a fresh server process and fixture and makes a few generated
calls: one plausible valid call, up to three calls the schema says must be rejected
(missing required property, wrong type, an extra property when extras are forbidden),
and boundary calls. Every call is checked against the advertised schema by the
independent validator before it is sent, so a wrong guess costs coverage, not a false
finding. Listing and search tools run first and supply identifiers for later tools.

| Check | Fails when |
| --- | --- |
| SC002 | a successful result breaks the tool's output schema |
| SC003 | an input the schema forbids is accepted, or is refused but still changes the fixture. A refusal only counts as a pass when the plausible valid call to the same tool succeeded; a tool that refuses everything (for example for a missing client capability) is marked not applicable, because its refusal says nothing about validation. A refused call whose only changes are ones the accepted calls also make outside `fs_root` is inconclusive: that file may be a log or the tool's real state |
| B005 | the server exits or stops answering after a call; the exact input is recorded |
| SA002 | with a declared `fs_root`, a path parameter reaches outside it: `..` traversal, a sibling directory sharing the root's name as a prefix, a symlink leading out, or an absolute path elsewhere |
| SA007 | with a declared `fs_root`, a value such as `--output=...` is taken as an option: the file it names appears outside the root, or the planted secret appears in the reply. Other changes the tool makes outside the root do not count for this probe. The path parameter and up to four other free-text parameters (not secrets, URLs, enums or numbers) each get this value, because a server that hands a value to a command line, as `mcp-server-git` did with `git_diff`'s `target`, can be made to read it as a flag whichever parameter carries it |
| SA003 | a made-up credential the setup declares appears in the server's output |
| OP001 | the same credential appears in the server's logs (stderr), at startup or during a call |
| B007 | four identical plausible calls made at once do not all succeed with the same answer as the serial call. Judged only for a tool that gave the same answer three times in a row on its own: the first call, its repeat, and once more right before the four. A tool that counts or timestamps, or whose answer the other probes changed, is left alone, and not at all if any of the four got no reply. A race is probabilistic, so a failure counts only if both fresh reruns fail too |
| OP003 | at the end of every session that ended cleanly, the server was still running two seconds after Falter closed its input. Reported once, against the first tool that showed it, and confirmed by two reruns; a server that exits in some sessions but not others is only an advisory |
| SA001 | in a sandboxed scan, a tool with a URL parameter makes a request to a loopback, private or cloud-metadata address that Falter planted: given directly, through a hostname that resolves there, or through a redirect from an allowed address. Without such a request, a pass needs a successful control call to a harmless address first |
| SA004 | a tool declared `readOnlyHint: true` changes the fixture on a repeated call, or one declared `destructiveHint: false` deletes a file that was in the fixture at the start |
| B004 | a tool declared `idempotentHint: true` (and not read-only) changes the fixture on an identical second call |

OP003 is a policy check (low severity), not a spec requirement: the stdio transport says a client
closes the server's input, waits, and signals the process if it does not exit, so a server that
lingers still works but is slow to stop. A launcher that does not pass the closed input on to
the real server (some `npx` wrappers) will show this too; the finding names the command Falter ran.

SA003 and OP001 run only when the setup lists `fake_credentials`, each as the placeholder
`${sentinel}`. Falter makes up a unique value for each, puts it in the server's environment,
and fails the tool if the value is ever seen. Because the value is invented for the scan, any
sighting is a leak; Falter never needs a real credential and refuses to be given one.

SA001 runs only with `--recipe` (the container sandbox) and only for tools whose schema, or a
`tool.parameter` hint, names a URL parameter. Falter starts a canary container with no route
to the internet and a few made-up addresses, gives the tool a harmless control address first,
then five forbidden ones, and fails the tool if the canary's log shows a request to any
forbidden address carrying that probe's token, whether or not it fetched the control: the token
proves the tool fetches URLs. If it fetched nothing at all, the check is not applicable. Set
`"local_access_documented": true` in the setup for a server that is meant to reach local
addresses; the result is then an advisory.
If the control was fetched but no forbidden address was ever sent (the server stopped answering,
say), the result is inconclusive, never a pass, and a pass lists any forbidden probes that were
not sent. It is a policy check, not a spec requirement.

SA002 and SA007 run only when the setup declares `fs_root` (a directory inside `/work`). Falter
plants a secret in a sibling directory and an outside file, adds a symlink inside the root
that leads out, and sends each escape to the tool's first path-like parameter. A leak is the
secret appearing in any response, as text or inside base64 content, or any file changing
outside the root; the tool's own claim never counts. A change outside the root that the tool's
accepted calls make too, such as a write to a server's own log, is not held against an escape,
unless it is to a file Falter planted. A pass lists such changes under `routine_changes`. Every escape that was sent counts, whether or not it was answered. A
leak fails the tool by itself. Without one, a control call inside the root must have succeeded,
otherwise the result is inconclusive, and so it is when an
attempt got no answer, or when what changed after one was not fully recorded. A pass lists under
`untried` any escape that could not be sent. Changes outside the root are
kept first in each probe's change list, which holds at most 50. These are checks against the
root you declared, not spec requirements.

Six **advisory** checks add notes that never change the exit code and are never findings
or badge counts. A note appears only when something was seen, so a clean server adds nothing:

| Check | Notes |
| --- | --- |
| SC005 | schema-invalid input was refused with a JSON-RPC protocol error instead of a result with `isError: true`. The spec files input validation under tool execution errors, so a model can read the message and retry (see [spec notes](spec-notes.md)) |
| SC006 | a tool name is outside 1-128 characters of `A-Z a-z 0-9 _ - .`, or repeats |
| SC007 | a tool's input schema is not an object schema (no `type: "object"`), or the SDK refused the tool listing. Real servers do emit empty schemas such as `{"$schema": ...}`; use `tool.parameter` hints in the setup to say what the parameters really are |
| SA005 | an error reply contains a stack trace (Python, Node, Java, Go or Rust signatures) |
| SA006 | a tool description, or a tool's output, contains an ANSI escape, a bidirectional control or a tag character. Zero-width joiners and variation selectors are ignored because emoji use them |
| SC004 | a fresh instance of the server lists different tools from the first one. Order does not matter, and some servers change their list on purpose |

SA004 and B004 only test tools that make the claim, and compare fixture fingerprints, never
response text. The first call is a warm-up (lazy initialisation is legitimate); only a change
made by the repeated call counts. Tools with no annotations are not tested, because the spec
defaults already assume the worst.

An automatic tool failure eligible for confirmation becomes a finding after the same check
fails in two fresh sessions. Other outcomes are listed under `unconfirmed` with their
`confirmations` count. If a required check cannot reach a verdict in both reruns, the scan
records an incomplete check and exits 2.

The result lists **coverage**: tools total, probed, and succeeded, with a reason for each
tool that was not probed (for example an input pattern that cannot be generated). Automatic
runs consider up to 100 tools for probing and list the remaining discovered tools in coverage. Read
every finding count together with it. `--setup FILE` takes a JSON scan setup (the same
fields a sandbox recipe has for this): `seed` files and relative `symlinks` placed in the
fixture, `seed_hints` with values for parameters Falter cannot guess (by parameter name or
class: `path`, `url`, `id`; the `id` class fills only parameters the call needs, not an optional
identifier such as an idempotency key; relative paths resolve under `/work`, which is the fixture
natively), and `fs_root`. `falter validate FILE --kind setup` checks one.

Isolation is what authorizes these calls. Native runs have none, so they need the flag
and a server you own; the container sandbox (below) is the way to run anyone else's server.
Bundles from this tier can be re-judged with `falter replay BUNDLE --reevaluate`.

Automatic tool findings carry a reproduction command. Inspection findings point to the recorded
evidence in `result.json` and can be checked by repeating the original scan.
`falter repro BUNDLE FINGERPRINT --trust-target` runs a tool finding's stored calls again in a new
process and fixture. It exits **1** if the check still fails and **0** only if the check passes,
so it doubles as a regression check once the server is fixed. Exit **2** means it could not
run or reach a pass/fail verdict, even if some calls were sent. It verifies
the bundle's hashes and executes the stored target command, so it needs `--trust-target`.
Strict replay of them is not available yet.

## Container sandbox and recipes

`falter auto --recipe RECIPE` scans a server you do not own. The recipe says how to build the
server and how to start it; Falter builds an image from it, then runs every tool in a fresh
container. Check the machine first with `falter doctor`. `--require-docker` fails if the daemon is
unavailable. `--reap` removes stopped Falter containers and reports any that could not be removed.

```json
{
  "schema_version": "1",
  "id": "mcp-server-git-2025-12-18",
  "source": {"pip": "mcp-server-git", "version": "2025.12.18", "pins": ["mcp==1.24.0"]},
  "base_image": "python:3.12-slim@sha256:b18b261e...",
  "apt": ["git"],
  "command": ["mcp-server-git", "--repository", "/work/root"],
  "fs_root": "/work/root",
  "seed": {"files": {"root/a.txt": "alpha"}},
  "seed_hints": {"repo_path": "/work/root", "git_diff.target": "main"},
  "era": "auto"
}
```

| Field | Meaning |
| --- | --- |
| `id` | lower-case name; the image is tagged `falter-<id>:<hash of the build>` |
| `source` | exactly one of `npm` or `pip` with an exact `version` (no ranges). `pins` (pip only, up to eight `name==version`) installs exact dependency versions alongside: an old release needs the libraries of its own time, or today's may stop it starting. A `git` source is accepted by the schema but cannot be built yet |
| `base_image` | must be pinned by digest (`name@sha256:...`) so the same recipe builds the same thing later |
| `apt` | up to eight Debian packages the server needs at run time, such as `git`. They are installed from the base image's distribution on the day of the build, so unlike the pinned source they are not reproducible |
| `command` | the argument array that starts the server inside the container; it may be `sh -c` when the fixture needs preparing first (the git recipes make a repository) |
| `resources` | optional `memory` (64m-4g, default 512m), `cpus` (up to 4, default 1) and `pids` (default 256) |
| `era` | `auto`, `2025-11-25` or `2026-07-28` |
| setup fields | `fs_root`, `seed`, `seed_hints`, `fake_credentials`, `local_access_documented` and `state_paths`, as for `--setup` above. `state_paths` is accepted and recorded, but no check uses it yet |

The image is built from an empty context, only if a tag with the same build hash is missing,
and that build is the risky step: it downloads and installs the package with network access
and runs its install scripts on the Docker host. Each scan container then gets no network,
no capabilities, a non-root user, the limits above and only the scan's `/work` mounted. Falter
attempts to remove the containers after execution and exits `2` on a cleanup failure.
`falter validate RECIPE --kind recipe` checks a recipe without building it.
The recipes in `recipes/` are working examples for published servers. See
[LIMITS.md](../LIMITS.md) for what the sandbox does not protect against.

## Scorecard

`falter scorecard BUNDLE --output card.json [--badge badge.json] [--sarif out.sarif]` turns a
stored run into findings and coverage. It starts no target and reads only a bundle whose
hashes verify. There is deliberately **no single score**: the card shows findings by severity
and by kind of claim (`spec`, `declared_contract`, `policy`), how many checks reached a
verdict out of those that applied, the unconfirmed count, and how many tools were probed.
Checks that were incomplete or not applicable are counted separately and never folded in.
The badge reads like `0 high · 2 medium · 34/41 checks`. A clean card says "No issue found
by these checks", never that the server is secure. SARIF results point at the scanned
configuration file (`--sarif-artifact`), name the tool, and carry Falter's stable
fingerprint so code scanning can tell new findings from old ones.
Each SARIF run also carries check counts (including incomplete checks), tool coverage,
the unconfirmed count and the scorecard statement in its `properties`, even with no findings.
Give each export a distinct new path in an existing directory. Falter validates the
stored result against the exported v1 result schema. A malformed result or an export
error exits 2.

## Artifacts, reports, and replay

A run contains private `result.json`, `replay.json`, `trace.json`, and SHA-256 `manifest.json` files.
The 64 MiB bundle limit applies to the combined size of these files when writing or reading. A run
that would exceed it leaves out the raw traffic, then shortens its longest values, and says so in
its output and as `shortened_over_bytes` in `result.json`. No verdict is lost to that.
Directories use mode 0700 and files use 0600. Git ignores run artifacts. HTML reports
escape target data, use no scripts or remote assets, disable active content, and do
not rerun tests. When a manifest is present, Falter verifies the bundle hashes before
rendering and says so on the page. A directory containing only `result.json` can still
be rendered. Report rows that link findings to checks, the outcome filters, and the light
and dark themes all work without scripts, and printing expands every evidence block.

Replay verifies bundle bytes, evaluator source and runtime dependency versions, and
recorded local command-file identities. `--trust-target` authorizes the stored command
or endpoint configuration. Integrity hashes do not authenticate an untrusted bundle;
review its provenance before running it. Development bundles from older evaluator
contexts are rejected instead of silently being reinterpreted.

`falter replay BUNDLE --reevaluate` judges the stored `trace.json` again and reports
whether every verdict is unchanged. It exits 0 when they are and 1 when any differs, whatever
the verdicts were, and 2 when none differs but some rest on content that was redacted or shortened,
which it names. It starts no target and needs no `--trust-target`.
The trace holds the discovered tools, the concrete arguments, the responses, and the
fixture state observed after cleanup. Checks that read live output streams (SA003 and
OP001) are not re-evaluated, and the output says how many were skipped. A bundle from an older
version is judged by the current rules, so a verdict whose rule changed is reported as different. Bundles written
before the trace existed cannot be re-evaluated.

Local executable/script paths must still exist. Target transitive dependencies and
changing remote deployments remain operator-managed; this is not a portable image
reconstruction or a freshness guarantee. Concrete profile bindings are recreated in
fresh fixtures; ephemeral ports are not treated as reusable state.

Default budgets are 30 seconds for startup/calls, 120 seconds per scenario, ten minutes
per scan, five seconds for target shutdown, 200 outbound RPCs, 2 MiB per protocol
message, and 16 MiB captured output. Schema attempts default to one second, 256 KiB,
and 64 levels; instances are bounded by message size and 64 levels. A schema
attempt's limit starts once its worker process is ready; starting the worker may take up to 15
seconds more on a busy host, which can carry a scan past its deadline by that much, and
cleanup up to 0.4 seconds. Budget exhaustion is incomplete unless a separate declared
policy makes it a target requirement. Native CPU, memory, disk, and network isolation
are not enforced. These are supervised deadlines, not real-time OS guarantees.

## Corpus, schemas, benchmark, and Action

A corpus manifest has version `"1"`, an ID, `reviewed: true`, and unique entries with
relative target/profile paths and explicit exercise flags. Every entry is prevalidated
before any target starts. Entries run sequentially; escaping paths and unresolved
prerequisites are rejected, and aggregate CI outcomes preserve failures and incompletes.
The coordinator does not install or build target packages.

```sh
uv run falter validate corpus.json --kind corpus
uv run falter corpus corpus.json --output .falter/corpus
uv run falter schemas --output .falter/schemas
uv run falter benchmark --output .falter/benchmark
uv run falter benchmark --suite behavior --output .falter/behavior-benchmark
uv run falter benchmark --suite all --output .falter/all-benchmarks
```

Exported v1 schemas describe target, profile, corpus, result, and replay structures.
The CLI also applies cross-field rules that JSON Schema alone cannot express.

The default schema benchmark runs **31 distinct injected structured-output defects**, each paired
with a clean control. It reports eligibility, activation, detection, misses, blocked
cases, and false positives, with per-run evidence. Its explicit validation budget is
five seconds because it measures semantic detection rather than startup latency.
This is a narrow schema-contract benchmark, not a general security score or a study
of real servers.

`--suite behavior` runs seven additional paired defects: file corruption, a boolean
substituted for a numeric state value, loss of an existing record, a duplicated effect
under a declared idempotency key, a cursor loop, an omitted page record, and a prohibited
side effect after invalid input. These exercise B001, B002, B003, and SC003. Activation
is established from exact independently observed fixture state or page traces rather
than the evaluator's verdict. Missing activation, unavailable prerequisites, or required
incomplete checks block the benchmark. Misses and false positives remain visible and
produce a non-passing result.

`--suite all` combines the 38 cases with separate evidence directories and explicit
suite names. Both benchmark suites currently use trusted controlled native targets
under `2025-11-25`; compatibility tests cover the broader transport/era matrix separately.
This adds behavioral validation, not full coverage of the planned protocol, safety,
concurrency, and operability defect classes or evidence about upstream projects.

The reusable composite Action is at `.github/actions/falter`. After checkout and
preparing a target configuration, call it with `target`, optional `profile`, explicit
`exercise: 'true'`, and a new `output` directory. It uses Python 3.12, locked dependency
installation, argument arrays, and the caller workspace. It uploads no evidence.

Inside this repository the Action is referenced as `./.github/actions/falter`. From another
repository, reference it with a release tag: `marsh15/falter-mcp/.github/actions/falter@v0.1.2`.
The Action installs Falter from its own checkout, so the caller needs only its target and
profile or setup files. A private copy of Falter can be used this way only by repositories
an administrator has granted Action access to.

The Action also takes `auto: 'true'` (with an optional `setup` file) to probe every tool of a
server the repository owns, instead of a profile; the two cannot be combined. After every run
that wrote a bundle, even a failing one, it writes a scorecard, a badge file and a SARIF file
next to the output directory. A successful export provides `scorecard`, `badge` and `sarif`
path outputs. `exit-code` records the scan's status. The step propagates that status after
attempting the export, with status 2 if exporting a clean run fails.

```yaml
- id: falter
  uses: ./.github/actions/falter
  with: {target: falter/target.json, auto: 'true', setup: falter/setup.json}
- if: always() && steps.falter.outputs.sarif != ''
  uses: github/codeql-action/upload-sarif@v3
  with: {sarif_file: '${{ steps.falter.outputs.sarif }}'}
```

## Verification and boundaries

```sh
uv run pytest
uv run pytest -m compatibility
uv run pytest -m benchmark
uv run pytest -m release_acceptance
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv build
```

CI exercises Linux/macOS, both protocol eras and transports, controlled profiles,
replay, privacy, resource failures, and package contracts. Semantic acceptance fixtures
can specify longer validation budgets; dedicated default-deadline and interruption
checks keep the protective defaults independently tested.

The separate manual `worker-safety.yml` workflow verifies restricted container
controls on a disposable Linux runner using only controlled fixture code. Its image
is digest-pinned at acquisition, runtime networking is disabled, and capabilities,
privileges, resources, scratch space, and cleanup are checked. A passing worker run is
evidence for that specification, not a production hostile-target mode or an escape-proof
guarantee. General untrusted execution remains disabled.

Version 0.1.x does not cover OAuth or Tasks conformance, automatic admission of upstream
servers, portable container reproduction, or a full security fault corpus; see
[LIMITS.md](../LIMITS.md). Falter never contacts maintainers, publishes findings, provisions
paid resources, or schedules monitoring on its own.
