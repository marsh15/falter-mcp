# ADR 0006: Confirm failures by reproduction

Status: Accepted (2026-11-19, as built)
Date: 2026-11-04

## Context

Real servers are not always deterministic. A single failure on a real server may come from timing, a flaky dependency, or the harness itself. A wrong public finding costs trust with maintainers.

## Decision

In the auto tier, a failure becomes a finding only if it reproduces in fresh containers 2 out of 2 times. Otherwise it goes in a separate unconfirmed list and does not reach the scorecard.

Each finding gets a stable fingerprint, a hash of the server ID, check ID, tool and probe class. The fingerprint supports de-duplication, the disclosure ledger, and noticing that an issue is fixed on a later scan. Each finding also carries a one-line repro command.

Some failures are attributed to the harness, not the server. An out-of-memory kill under Falter's own memory cap is one example.

## Consequences

- Scan time rises by about two reruns, only for failing cases.
- Flaky servers show up as unconfirmed, not as findings.
- The clean-reference benchmark gate counts unconfirmed items too, so confirmation cannot hide a false positive from our own tests.

We chose precision over catching every intermittent bug.
