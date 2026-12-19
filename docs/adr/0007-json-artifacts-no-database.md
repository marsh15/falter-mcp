# ADR 0007: JSON artifacts, no database

Status: Accepted (2026-11-19); the corpus index is not built yet, see the note at the end
Date: 2026-11-04

## Context

Each scan produces small, capped traces of about 1 to 5 MB per server. The corpus is planned at about 25 servers. A database adds setup, migrations and another thing for contributors to run.

## Decision

Results, traces and the corpus index are JSON or JSONL files with SHA-256 manifests, as today. The corpus index is keyed by recipe, image digest and check-set version, so unchanged entries are skipped and an interrupted run can resume. Work is scheduled with a bounded asyncio semaphore. Larger scans use CI matrix sharding.

The private disclosure ledger is a JSON file in a separate private repository.

## Consequences

- Nothing to install or migrate. Bundles can be read with ordinary tools.
- Querying across many runs is limited.
- Revisit SQLite when the corpus passes about 500 servers, or when scans watch for new releases.

We chose not to add a queue, a hosted service or Kubernetes.

## Implementation note

Run bundles are JSON with SHA-256 manifests, as decided. The corpus index is not built: `falter corpus` today runs a reviewed list of native targets one after another, with no recipe entries, no index keyed by recipe and image digest, no resume and no semaphore. The disclosure ledger does not exist yet either.
