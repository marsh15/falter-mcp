# ADR 0004: No single score

Status: Accepted (2026-11-19, as built)
Date: 2026-11-04

## Context

A scorecard for many servers invites a ranking number. Servers differ a lot. A time server has little to test. A filesystem server has many write paths. One number would rank them unfairly and would hide which checks actually ran.

## Decision

The scorecard shows findings and coverage, with no combined score. It lists findings by severity and class (spec, declared contract, policy). It also lists how many tools had at least one successful call and how many checks applied.

The badge reads like `falter · 0 high · 2 medium · 34/41 checks`. The check count covers applicable, non-advisory checks that reached a pass or fail. Incomplete and not-applicable checks are shown separately and are never folded into it. Advisory findings never count toward the badge.

A clean result is worded "no issue found by these checks". Falter never claims a server is secure.

## Consequences

- Readers can see what was and was not tested.
- Servers cannot be sorted into a leaderboard by score.
- Reports must show coverage next to every finding count.

We chose not to publish a median score for the corpus.
