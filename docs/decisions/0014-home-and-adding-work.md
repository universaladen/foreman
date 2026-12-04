# 0014: One Home screen, and adding accepted work to your branch

Status: accepted, 2026-12-04

## Context

The eight screens of the brief showed everything at once and gave no starting point. Accepted work stayed on Foreman's branch, so the last step was a git command typed by hand.

## Decision

- The app opens on Home, which walks one change from a sentence to your branch. History lists changes. The eight screens stay, behind "Show advanced".
- Foreman may change your branch in exactly one case: you press a button that says it will. Nothing does it automatically, and each task is still reviewed.
- It refuses, changing nothing, unless it can be done cleanly: you are on a branch of your own, no merge is unfinished, no tracked file has uncommitted changes, your branch contains the commit the work started from, and a trial merge finds no conflict. Git itself refuses to overwrite an untracked file.
- A branch that has not moved is fast-forwarded to the exact commits that were verified. One that has moved gets a merge commit, and you are told the combination was not tested.
- The earlier position is kept under `refs/foreman/before-add/<objective>`, and the addition is recorded in the activity log.

## Consequences

- "Foreman never changes your branches" is no longer true; the documents say when it does.
- Repository hooks stay disabled for this merge, as for all of Foreman's git commands, so your own merge hooks do not run.
- The command line has no equivalent yet; merge the integration branch yourself there.
- Undoing an addition is a git operation: rollback shows the revert command, and the earlier position is kept.
