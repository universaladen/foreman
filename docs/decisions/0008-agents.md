# 0008: Agents are data, and their limits are enforced by code

Status: accepted, 2026-12-02

## Decision

- An agent is a TOML definition: instructions, allowed actions, writable paths, engine preferences and limits. Built-ins ship with Foreman; your files adjust or add agents; plugins can add.
- Effective write rights are the intersection of the task's scope and the agent's paths, enforced in the tool policy and in verification. Prompts guide; code enforces.
- Read-only agents (`security`, `reviewer`) have no writable paths and cannot be given any.
- An agent's limits can only tighten global limits.
- A run's final report is stored and handed to dependent tasks. Read-only tasks may be verified with a `mentions` check, which proves coverage of topics, not correctness; a human still reviews.
- A broken agent file is reported and ignored; it never removes a built-in agent.

## Consequences

- Role behaviour is auditable and editable without code.
- Small models can satisfy a `mentions` check with a poor report (seen live with a 3B model); review remains the real gate.
- The plan-time scope check is heuristic for wildcards; the run-time check is exact.
