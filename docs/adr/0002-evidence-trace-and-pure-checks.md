# ADR 0002: Evidence trace and pure check evaluators

Status: Accepted (2026-11-19); the event log is not built, see the implementation note
Date: 2026-11-04

## Context

The executor decides verdicts inline. Four checks (B001, B002, B003 and SC003) share one block of about 100 lines in `executor.py`. That block changes outcomes after the fact. Check IDs appear in five places, kept in sync by hand. Checks cannot be tested alone. A recorded run cannot be judged again without running the target.

## Decision

The executor becomes a recorder. It writes an append-only, bounded trace in JSONL. The trace holds events such as wire messages, call starts and ends, fixture snapshots, container diffs, canary hits and stderr chunks. Every event has a sequence number and a case ID.

Checks become pure functions in a registry. Each check declares its ID, family, class, severity, spec reference, eras, tiers and version. A check reads the trace and returns a result. It does not call the target.

The 10 existing checks move to the registry with no behavior change. The 383 existing tests and the 38 benchmark cases are the oracle.

## Consequences

- `falter replay --reevaluate` gives the same verdicts from a stored trace, with no target running.
- Each check gets a unit test over a synthetic trace.
- Adding a check means one module and one test.

We chose not to keep verdict logic in the executor. We chose not to keep check IDs in several places. The migration is unproven until the M1 gate passes.

## Implementation note

The first version stores one record per case in `trace.json` instead of an event log. It holds the discovered tools, the concrete arguments, the responses, and the fixture state seen after cleanup. `evaluation.evaluate_case` turns that record into check results, and `falter replay --reevaluate` runs it again with no target. Checks that need live stdout or stderr (SA003, OP001) are not re-evaluated. The event log described above comes with the sandbox, which adds event kinds the executor does not record today.
