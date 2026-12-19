# Security and private reporting

Version 0.1.0 runs a target in one of three ways, with different trust:

- **Native** (`falter run`, `falter auto --allow-native-auto`): a maintainer-owned stdio
  server started as an ordinary process. There is no sandbox; the target is trusted.
- **Endpoint**: an operator-managed Streamable HTTP server that Falter only talks to.
- **Container sandbox** (`falter auto --recipe`): a third-party stdio server built from a
  pinned recipe and run in a fresh container per tool, with no network, no capabilities, a
  non-root user and resource limits. This is a hardening layer, not a security boundary
  against a container escape, and building the image runs the package's install scripts
  with network access on the Docker host. See [LIMITS.md](LIMITS.md).

A weakness in the sandbox's isolation, or anything that lets a scanned server reach the host,
its network or its secrets, is a security issue in Falter and should be reported as below.
The separate controlled worker acceptance test is not an advertised execution mode.

## Reporting an issue

Do not put suspected vulnerabilities, credentials, replay bundles, or confidential
target details in public issues or pull requests. Report them privately through GitHub's
private vulnerability reporting: open the repository's **Security** tab and choose
**Report a vulnerability**. If that option is not available, contact the repository owner
through an existing trusted private channel to arrange a confidential handoff.

A useful report includes:

- The exact Falter commit, Python version, platform, and dependency lock identity.
- The affected command and whether it used native execution, an HTTP endpoint, or the
  container sandbox (with the recipe and the Docker version).
- The applicable requirement or configured contract and expected versus observed behavior.
- A minimal reproduction using controlled fixtures and synthetic values.
- Known preconditions, actual impact, and whether the result repeats in fresh state.
- Relevant bounded diagnostics with secret values removed.

Review a stored command and its provenance before replaying it. `--trust-target` is
explicit authorization to execute the stored target; artifact integrity verification
does not authenticate the author or establish safe execution.

## Findings in tested servers

Keep new server findings private while validating applicability, target identity,
independent observations, clean controls, and fresh replay. Distinguish a confirmed
contract violation from an advisory, unavailable prerequisite, or harness failure.
Do not infer credential theft or a containment escape from an ordinary transport or
capture failure.

Maintainer contact, named security claims, publication, and uploads of confidential
evidence require explicit human approval. Research must use owned fixtures and synthetic
credentials, never production side effects or real user secrets. No disclosure deadline
or publication commitment is implied by opening a private investigation.

## Dependency and control changes

Review lockfile changes together with their source and compatibility impact. A clean
advisory lookup is a point-in-time result about known advisories, not proof that a
dependency is safe. Preserve offline schema evaluation, explicit environment mappings,
bounded capture, cleanup, and non-passing outcomes for required incomplete checks.
