# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

The primary reader is an MCP server maintainer who has just run Falter against their own server,
locally or after a CI job went red. Their job is to learn whether the gate passed, what broke,
what was expected against what was observed, and how to reproduce it. Reviewers and security
evaluators also read reports as evidence, but they come second.

## Product Purpose

Falter is a behavioral regression tester for Model Context Protocol (MCP) servers. It validates
advertised schemas, runs approved scenarios or generated test cases, and compares responses with
independent observations such as filesystem state and process liveness. Each run saves a private
evidence bundle for review, reporting, and replay. Success is a maintainer who reaches the cause
of a failure from the report without opening raw JSON first.

## Positioning

Falter does not trust a server's own response: verdicts come from independent observations (the
file actually on disk, the process actually alive, the request the canary actually received),
recorded as evidence and judged by pure checks that can be re-evaluated offline and replayed.
There is deliberately no single score (ADR 0004): the CLI gate exits `0`, `1` or `2`.

## Operating Context

`falter run`, `falter auto` and `falter replay` write a bundle (`result.json`, `trace.json`,
`replay.json`, `manifest.json`). `falter report BUNDLE` renders one standalone HTML file from it,
opened locally in a browser, attached to tickets or audits, and printed. `falter scorecard`
exports SARIF and badges for CI. Findings carry fingerprints, rule bases, evidence references and
reproduction hints (`falter repro`, `replay.json`).

## Capabilities and Constraints

- Check outcomes: pass, fail, advisory, not_applicable, unsupported, blocked, inconclusive,
  harness_error. Checks are required or optional. Findings have severity and confidence.
- The report renders untrusted scan data. It stays script-free and offline under a strict CSP
  (`default-src 'none'`), with no web fonts, CDNs or network requests. Everything is escaped,
  and the file is written owner-only.
- Raw evidence must never be hidden: every check's full JSON evidence stays reachable, even where
  the page summarises it.
- The report must print cleanly (tickets, audits, PDF).
- Results can be large (automatic scans produce many checks across many tools) or nearly empty.

## Brand Commitments

Name: Falter. Voice: precise and neutral, like a lab or audit record. It states what was observed
and expected and makes no judgement beyond the gate. No existing logo or visual identity.

## Evidence on Hand

Real bundles come from `examples/configure_demo.py` (`fixed` passes, `broken` fails B001) and the
recipes under `recipes/`. There are no customers, testimonials or benchmarks to cite in the
report beyond `BENCHMARKS.md`; none may be invented.

## Product Principles

- Evidence over assertion: show the observation behind every verdict.
- The gate is the answer: lead with pass, fail or incomplete, and why.
- Nothing hidden: summaries point into the raw record and never replace it.
- Calm under volume: one failing check and three hundred passing ones must both read well.

## Accessibility & Inclusion

WCAG 2.2 AA contrast. Status is never conveyed by colour alone. The page works by keyboard and in
print.
