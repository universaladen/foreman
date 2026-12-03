# 0002: Code owns the workflow; evidence decides completion

Status: accepted, 2026-12-01

## Context

Agents can claim success wrongly, and long autonomous runs must survive restarts.

## Decision

A deterministic state machine controls tasks. Models return plans and results as validated data. A task is done only after Foreman runs its acceptance checks, inspects the diff and obtains a separate review, or the user signs off.

## Consequences

Predictable, resumable and auditable, at the cost of flexibility and extra model usage.
