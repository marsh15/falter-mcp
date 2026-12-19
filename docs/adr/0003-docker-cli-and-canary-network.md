# ADR 0003: Docker CLI subprocess and a canary network namespace

Status: Accepted (2026-11-19, as built)
Date: 2026-11-04

## Context

The sandbox needs to start containers, read `docker diff`, and clean up. `isolation.py` already builds a hardened `docker run` argument list, and tests cover it. SSRF checks (SA001) need somewhere safe to send requests and a way to see which ones arrive.

## Decision

Falter calls the `docker` command line through a subprocess. It does not use the Docker SDK or OpenSandbox in v1.

For SSRF probes, a canary container runs with `--network none` and adds a few addresses on its loopback interface: a global-unicast control address, a private address, and the cloud metadata address. It also runs a DNS sink. The target joins the canary's network with `--network container:<canary>`, so it shares a network namespace that has no route to anything else.

A global-unicast control address is used because documentation ranges such as 198.51.100.x count as private in common URL guards, which would make well-guarded servers look untestable. This is safe only because the namespace has no way out. A test must check that invariant, and a startup check must confirm the control address is global.

## Consequences

- One fewer dependency. The argument list is already tested.
- Docker is a hardening layer, not a security boundary. The runtime is recorded in results.
- gVisor and OpenSandbox are possible later backends behind the same interface.

We chose not to add the Docker SDK. We chose not to publish canary ports to the host.

## Implementation note

The Docker CLI subprocess part is built (`sandbox/runtime.py`): each session is a container with no network (`--network none`), no capabilities, a non-root user and resource limits, always removed. The canary network is built too (`sandbox/canary.py`): a scan starts one canary container when any tool has a URL parameter, tools join its network with `--network container:<canary>`, and the canary's request log is read from a bind-mounted directory on the host. Tools without a URL parameter keep `--network none`. Both are always removed, and Docker tests check that no container is left over and that the internet is unreachable from inside the canary.
