# ADR 0001: Isolation authorizes execution, not annotations

Status: Accepted (2026-11-19, as built)
Date: 2026-11-04

## Context

MCP tools carry annotations such as `readOnlyHint` and `destructiveHint`. The server sets them itself. The spec defaults are `readOnlyHint: false` and `destructiveHint: true`. The plan verified these defaults in the installed SDK.

Falter's profile tier calls only the tools that a hand-written profile approves. Writing a profile for every server does not scale to a corpus of about 25 servers. The auto tier calls generated probes on servers that have no profile. Some of those tools write files or delete data.

## Decision

A call in the auto tier requires isolation. The sandbox is the default. Native execution is allowed only when the target sets `maintainer_owned: true` and the operator passes `--allow-native-auto`.

Annotations never grant permission to call a tool. Checks compare annotations with observed behavior. SA004 is one example.

## Consequences

- Third-party servers run in a container with no external network, no host environment variables and no Docker socket.
- Native auto runs record that they were not sandboxed.
- A server can declare itself read-only and still write. The annotation check exists to catch that.

We chose not to let annotations gate calls. We chose not to build a hostile-code sandbox for native and endpoint modes, because those modes run code the maintainer owns. The profile tier stays for deeper checks.
