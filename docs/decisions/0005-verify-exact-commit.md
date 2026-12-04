# 0005: Verify and accept an exact commit

Status: accepted, 2026-12-01

## Context

Checks run in the folder where work was done can pass because of files that are never committed, and can leave their own files behind. Merging after verification can produce a combination nobody tested.

## Decision

Foreman commits the submitted work, checks that commit in a disposable checkout, and accepts it only by fast-forwarding the objective's integration branch. If the branch has moved, the task returns to rework. Only one writing task per objective may have unaccepted changes.

## Consequences

- What is accepted is what was tested.
- Checks must set up their own dependencies, which costs time.
- Writing tasks within an objective are effectively serial. Parallel writers need scope analysis and re-verification, planned for Phase 7.
- Merging into your own branch stays a manual step until approvals exist. (Since [0014](0014-home-and-adding-work.md) the desktop app can do it when asked.)
