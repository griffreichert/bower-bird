# 2. Project bower is the next wedge, library flow keeps running

Date: 2026-11-22

## Status

Accepted

## Context

Issue: #34

Bower Bird today shelves external sources (Telegram sends, X links, clips, PDFs) into a vault graph. Griffin hoards with it and rarely retrieves. The narrower problem he wants to solve is knowledge management for engineers working with coding agents: decisions, experiment results and repo facts from agent sessions get lost, so agents re-litigate decisions and rerun experiments. Asked which wedge goes first, Griffin answered on 2026-11-22: "project bower but i still want to keep the current vault / telegram/ twitter flow running".

## Decision

The next product work is the project bower: a Bower Bird hatched per project that harvests knowledge from its agent sessions, issues, commits and notes, and serves it to agents and to Griffin. The library flow (vault, Telegram, X resolver, clipper, cron pull, weave, Anki) keeps running unchanged alongside it.

## Consequences

The project bower spec is planned on wayfinder map #34 before any build. Project bower work must not regress the library flow. The invariants "owns `BowerBird/`" and "research profile only" need amendment before a project bower writes outside `BowerBird/` (#39).

## Options dropped

- Library mode polished into a product first. Its retrieval waits on a human to pull, which is the hoarding problem.
- Both modes on one core from the start. Too wide for a first specific problem.
