# Limits

These limits apply to Falter 0.1.x. Use Python 3.12 or 3.13 on Linux or macOS.

- Treat bundles as private. Redaction covers known values, any JSON spelling of them, long
  lines of a multi-line value, and a value cut off by a length limit. Values transformed some other way can still appear in evidence.
- A bundle is limited to 64 MiB. When a run would exceed it, the raw protocol traffic is left out
  first and `raw_omitted` counts the messages. If that is not enough, the longest recorded values
  are shortened until it fits, and `shortened_over_bytes` says above which size. Every verdict is
  kept, but `replay --reevaluate` cannot confirm one that rests on a shortened value, and a finding
  whose calls or tool definition were shortened cannot be run again with `repro`. A server that lists a great many
  tools or gives them enormous names can still exceed the limit: the run then exits 2 without a
  bundle.
- Under load, a deadline can expire before a required check finishes. Review the
  incomplete result and retry in a fresh output directory with sufficient resources.

## Execution and safety

- Native and endpoint modes have no hostile-code sandbox. They are for targets you own.
- Docker is a hardening layer, not a security boundary.
- Installing third-party packages runs their code. Do it only on disposable builders. Full corpus runs are meant for ephemeral CI runners, not a personal machine.
- The container sandbox supports stdio servers only. It runs the server with no network, no
  capabilities, a non-root user, memory, CPU and process limits, and only the scan's temporary
  directory mounted. It is still Docker: a hardening layer around untrusted code, not proof
  against a container escape. On macOS the Linux VM Docker runs in is an extra boundary.
- The **image build** is the riskier step: it downloads and installs the package, running its
  install scripts, with network access. It uses an empty build context and no host mounts or
  secrets, but it still runs someone else's code on the Docker host. Build on a machine you can
  throw away, or accept that risk knowingly. The Docker client passes its configured proxy
  settings to the build, since installing packages can need them; scan containers get every
  proxy variable set empty instead.
- Environment values given to a container appear in `docker inspect` and process listings, so
  only made-up values are ever passed (the planted credentials), never real ones.
- There is no real network inside the sandbox, so servers that need one cannot be exercised.
  A tool with a URL parameter gets a second container, the canary, whose network namespace
  holds a few made-up addresses and nothing else; it has no route to the internet or the
  host. The SSRF check (SA001) only sees requests to those addresses. Redirects and
  hostnames are covered, but a server that reaches its target some other way (a raw socket
  to a literal IPv6 address, say) is not probed.
- A container the memory limit kills is reported as inconclusive, never as a server defect.
  Docker does not always report that kill, so any sandboxed server that dies of SIGKILL (exit
  137) is inconclusive too, including one that kills itself.
- `replay --trust-target` checks the recorded hashes of the target's executable and script
  arguments before starting it, but does not hold those files open: whoever can write them in
  between can swap the code, and files the command loads later are never hashed. `repro` checks
  only the bundle's own hashes, because the server is expected to have changed since the scan.
  Keep a target's files where only you can write them.
- Windows hosts are not supported. Servers that need a TTY are reported as unsupported.

## What a result means

- "No issue found by these checks" does not mean a server is secure.
- Coverage depends on what a tool can do without real credentials or backends. Tools that need them may only return errors. Coverage is reported next to findings.
- Path checks need a declared filesystem root. Without one they are not applicable.
- SSRF findings follow a stated policy, not the MCP spec. A server that documents local access is reported as advisory.
- There is no single score.

## Out of scope for v0.1

- Tasks, OAuth and MCP Apps checks.
- Delegating to the official conformance suite.
- Rate-limit behavior.
- Detection of prompt injection or hidden instructions in tool output.
- HTTP servers inside the sandbox.
- Git sources in recipes (only npm and pip packages can be built).
- Recipe `apt` packages are installed at whatever version the base image's distribution
  serves on the build day, so a recipe that uses them is not fully reproducible.
- Path escapes are aimed at plain files. A server that only acts on what it recognises (a
  git server that needs a repository at the target, say) refuses them for that reason, so a
  containment bypass of that kind, such as CVE-2025-68145 in `mcp-server-git`, is not detected.
- Option injection (SA007) is seen only when the injected flag makes a file appear outside the
  root or leaks the planted secret. A flag that does something else, as in the `git_checkout`
  half of CVE-2025-68144, is not detected.

This is selected behavioral coverage, not full MCP conformance certification.
