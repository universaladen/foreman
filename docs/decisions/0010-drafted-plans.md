# 0010: A plan is drafted by a read-only task, and is only a proposal

Status: accepted, 2026-12-02

## Decision

- Drafting reuses the task machinery: the project-manager agent, read-only, with the same file policy, routing, consent, retries and usage accounting as any task, on any engine.
- Foreman, not the model, judges the reply. A plan that fails validation goes back to the agent with the exact problems; after the attempt limit the draft is abandoned.
- Validation never runs a command. It checks structure, agents and their paths, that programs exist (`which`), that shells and downloaders are not used, that paths exist, and that tasks changing nothing are not judged by a command.
- Nothing is loaded without you. The draft is accepted or discarded after you read it, and loading still shows every command.
- A report reads the records; it adds none.

## Consequences

- A drafted plan is as safe as one you wrote, but not as correct: live, a 4B model produced valid plans with a check that could never pass and a description that contradicted the goal. Foreman cannot detect that; reading the plan is the safeguard.
- Each rule came from a real failure and can be tightened. A rule that rejects too much costs only another attempt.
- A draft leaves a small finished objective in the history.
