# 0004: Worktrees for isolation, Docker for autonomy

Status: accepted, 2026-12-01

## Context

Windows 11 Home has no Windows Sandbox. Command allowlists cannot contain a permitted program.

## Decision

Each writing task uses its own git worktree and branch; the user's checkout changes only on an approved merge. Autonomous mode runs commands only inside Docker and is disabled until that runner passes its tests.

## Consequences

Projects need git. Autonomous mode is unavailable until Phase 9. Supervised and semi-autonomous commands run with the user's rights.
