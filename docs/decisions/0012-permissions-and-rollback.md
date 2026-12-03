# 0012: You approve commands; rollback touches only Foreman's branches

Status: accepted, 2026-12-02. The four choices below were made by the user.

## Decision

- **Nothing is accepted without review.** The autonomous level stays unavailable.
- **Each new command asks once per project** (every attempt when supervised). Shells, downloaders, system installers, elevation, system tools and deleting commands are refused outright. Package installs are allowed only with approval and are marked.
- **Rollback changes only Foreman's branches.** For work already merged by the user, Foreman shows the command and runs nothing.
- **The Docker sandbox is optional per project**, with no network and a read-only copy.

Further choices made while building:

- Approval is checked where commands run, so a task created before the policy, or edited in the database, is still held to it.
- Removing or changing a sandbox withdraws the project's approvals.
- A Docker failure blocks the task instead of costing the agent an attempt.
- Secret detection in changes is stricter than log redaction, which would flag ordinary code.
- Foreman refuses to run anything with administrator rights unless told to.

## Consequences

- One more interruption the first time a command appears; none after, in semi-autonomous mode.
- The command policy judges words, not behaviour. It is not a sandbox.
- Rollback is reversible with git, using the kept refs.
- The digest chain makes casual tampering visible; it is not proof against someone who rewrites the whole database.
