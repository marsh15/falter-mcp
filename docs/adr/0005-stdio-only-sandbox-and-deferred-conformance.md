# ADR 0005: Stdio-only sandbox, conformance suite deferred

Status: Accepted (2026-11-19, as built)
Date: 2026-11-04

## Context

Most open-source servers support stdio. Publishing ports into an internal Docker network does not work, so running HTTP servers inside the sandbox needs a proxy. The official conformance suite is TypeScript, needs an HTTP endpoint, and leans on its own fixture tools, which real servers do not have. The Python SDK used here does not implement the Tasks extension. OAuth checks need a test identity provider.

## Decision

In v1 the sandbox runs stdio servers only. HTTP endpoints stay supported as operator-owned targets outside the sandbox.

Falter does not call the conformance suite in v1. It implements only the protocol checks that its tool-level checks depend on (result type, cache hints, unknown-method errors). The README points users to the conformance suite for full protocol compliance.

Tasks, OAuth and MCP Apps checks are left for a later version. Inspection may record which extensions a server advertises without judging them.

## Consequences

- The scope fits the six-week plan.
- HTTP-only servers are not scanned by the corpus in v1.
- `LIMITS.md` lists these gaps.

We chose not to build an HTTP-in-sandbox proxy or ingest conformance results yet. An optional `--with-conformance` mode may come after launch.
