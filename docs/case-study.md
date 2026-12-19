# Falter

Falter is a regression tester for Model Context Protocol (MCP) servers. It gives maintainers
a CI verdict and a reviewable record of what happened when a server handled a request.

## The problem

An MCP server can advertise a valid schema and return a successful tool response while
writing the wrong value to disk, applying an operation twice, or omitting a record from a
paginated result. Checking the response alone misses failures that show up in the server’s
effects. A useful regression test needs to check both.

## The design

Falter records protocol responses, fixture observations, and process signals in a trace.
Checks evaluate that trace and point reviewers to the evidence behind each finding. The HTML
report keeps the requirement, observed result, and evidence together. The same bundle can
be reviewed or re-evaluated offline. [Evidence and trace design](adr/0002-evidence-trace-and-pure-checks.md)

Eligible automatic failures need agreement from two fresh reruns. A one-off observation
stays visible, and missing confirmation evidence can leave the required check inconclusive.
The gate keeps findings, incomplete checks, and coverage visible so maintainers can see
what a run established. [Confirmation policy](adr/0006-confirm-failures-by-reproduction.md) ·
[Decision on scoring](adr/0004-no-single-score.md)

Docker recipe runs use fresh containers with resource limits. A separate canary service can
record outbound requests within the isolated test network. The canary provides an observation
independent of what the target reports. [Container and canary design](adr/0003-docker-cli-and-canary-network.md)

## Results

The recorded SDK benchmark detected 78 of 78 seeded-defect runs across 26 defects, with
zero findings in six clean control runs. The historical benchmark detected CVE-2025-68144
in the affected `mcp-server-git` release 2025.11.25. Across the two historical server families,
the expected vulnerability class appeared in all six affected-version runs and in none of the
nine fixed-version runs. These measurements apply to the recorded fixtures and versions.
[SDK benchmark](../BENCHMARKS.md) · [Historical benchmark](benchmarks/historical.md)

The [sample report](sample-report.html) shows a small file-writing fixture whose tool
response reports success while the independently observed file contains the wrong value.
