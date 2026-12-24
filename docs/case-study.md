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

The recorded SDK benchmark detected 78 of 78 seeded-defect runs (26 cases over 23
different defects), with zero findings in six clean control runs. The historical benchmark detected CVE-2025-68144
in the affected `mcp-server-git` release 2025.11.25. Across the two historical server families,
the expected vulnerability class appeared in all six affected-version runs and in none of the
nine fixed-version runs. These measurements apply to the recorded fixtures and versions.
[SDK benchmark](../BENCHMARKS.md) · [Historical benchmark](benchmarks/historical.md)

The [sample report](sample-report.html) shows a small file-writing fixture whose tool
response reports success while the independently observed file contains the wrong value.

## My role and the verdict policy

I set the project direction, made decisions about how Falter interprets evidence,
and approved the 0.1.0 release. I used AI coding assistants for implementation,
debugging, regression tests, documentation and release preparation.

I wanted a maintainer to be able to explain a CI failure from the evidence alone.
One difficult decision was how to handle a missing control observation. For SA001,
I chose to count a confirmed, policy-prohibited request even when the control request
never arrived. The recorded request provides direct evidence. If neither request
arrives, the same conclusion would be unjustified.

The distinction between missing evidence and evidence of failure also matters in
the file-writer demo. A missing server makes the run incomplete. A successful reply
paired with incorrect file contents gives the maintainer a specific defect to fix.
A useful next improvement would be to show which inputs replay can verify before
a maintainer decides whether to rerun a saved command.
