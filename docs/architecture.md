# Architecture

Sections marked **planned** describe design that has no code yet.

## Layers

```
      cli | desktop         command line  |  Qt app
          \                 /
                 service                 one interface for every front end
                    |
         providers | runtime             adapters  |  tool loop
                    |
                  core                   state machine, plans, verifier,
                    |                    orchestrator, scheduler
        persistence | workspace          SQLite  |  git worktrees
                    |
                  tools                  processes, job objects, locks
                    |
              observability
                    |
          config | security
                    |
                 domain                  pure data types and rules
```

Dependencies point downward. `import-linter` enforces the order, keeps `cli` out of `persistence`, `providers`, `runtime`, `workspace` and `tools`, and keeps I/O out of `domain`. A new package must be added to the contract in `pyproject.toml` in the same change.



## Domain model

```
Project ─┬─ Objective ── Task ── TaskRun ── CheckResult, DiffReport,
         ├─ Milestone     │                  ReviewResult, SignOff
         ├─ MemoryEntry   └─ CommandCheck | ManualCheck
         └─ Approval
AgentDefinition ── ModelPreference ──> BackendDescriptor, ModelDescriptor
Event: append-only record of what happened
```

Milestones, memory entries, approvals and agent definitions are defined but not yet stored or used.

## Task lifecycle

```
PENDING -> READY -> RUNNING -> VERIFYING -> REVIEWING -> DONE
                      ^            |             |
                      +--- REWORK <+-------------+
BLOCKED -> PENDING (your retry)        CANCELLED
```

| State | Meaning |
|---|---|
| pending | Waiting for dependencies |
| ready / rework | May start an attempt |
| running | Someone is doing the work |
| verifying | Foreman is inspecting changes and running checks |
| reviewing | Checks passed; waiting for review or sign-off |
| blocked | Needs your decision: attempts exhausted, a dependency cancelled, or a workspace problem |

`FAILED` and `AWAITING_APPROVAL` exist but nothing enters them yet.

Only `state.complete()` reaches `DONE`, and only when:

1. every command check has passed, as observed by Foreman;
2. every manual check has your approval;
3. the latest review approves, and an agent has not reviewed its own work;
4. changes were inspected, and anything flagged was explicitly accepted by you.

Flags: changes outside the declared scope (including any change by a read-only task), symbolic links and submodules, deleted test files, and a writing task that changed nothing.

## Verification and integration

1. Commit everything not ignored in the task's worktree. This commit is recorded and is the only thing later accepted.
2. Compare it with the accepted work it started from.
3. Check it out into a disposable folder and run the checks there.
4. On acceptance, fast-forward the objective's integration branch to that commit.

If the integration branch moved after verification, the combination was never checked, so the task returns to rework. A task that resumes later first merges newly accepted work; a conflict blocks it.

Per objective, one writing task at a time may have unaccepted changes. Read-only tasks are not restricted. Blocked and cancelled tasks do not hold that slot.

## Concurrency and recovery

- Whoever works on a task holds an operating-system lock for it. Windows releases it if the process dies.
- `recover` (also run when the scheduler starts) looks for active tasks whose lock is free. An interrupted automatic attempt is recorded as failed and retried; an interrupted verification resumes on the same commit; hand work is left alone.
- Each state change and its events are written in one SQLite transaction (WAL, full synchronisation). Events and evidence cannot be updated or deleted through the database's own rules.
- Child processes are placed in a Windows job object, so they end with their run, or with Foreman.

## Automatic execution

`core.executor.Executor` is the contract: accept a task, work in the given folder, report what happens, and return or raise a `BackendError`.

- `Scheduler` runs executors up to `max_parallel_runs`, and no executor beyond its session limit, which operating-system locks share between processes.
- A project must allow an executor before it receives anything.
- A retry is told why the last attempt failed and resumes the same session when there is something to resume.
- A usage limit or outage does not count against the task's attempts. These and sign-in failures stop that executor for the rest of the run.
- Another process cancels a running attempt by leaving a request that the owner watches for.

One process: the desktop engine (planned) will run on its own asyncio thread and talk to the interface through commands and events.

## Claude Code

```
foreman run
  └─ claude -p  (restricted, deny by default, file tools only)
       ├─ before every tool use: python -I -m …claude_code.hook policy.json
       │     └─ security.tool_policy: allow or deny
       └─ stream-json output ─> events, session id, usage, transcript
```

The prompt goes through standard input. Each attempt has a folder under `logs/runs/` holding the policy, the settings passed to Claude Code and a redacted transcript. The reasons for this design are in [decision 0006](decisions/0006-claude-code-permissions.md).

## Model providers

```
ModelAgentExecutor (runtime)
  ├─ ModelProvider.complete(conversation, tools)   openai_compat | anthropic | ollama | plugin
  ├─ for each tool call: security.tool_policy, then tools.files
  └─ History: redacted conversation, resumable by the same backend and model
```

`providers.http.ApiClient` handles addresses, brief retries and error translation. `providers.catalog` holds the built-in presets and loads plugins. Before each request the runtime estimates its size and drops old tool output to fit the model's window.

## Routing and fallback

`core.routing.PreferenceRouter` turns your ordered preferences for a task's agent into engines. The scheduler takes the first one that the project allows and that is still working, and records why on the run. A busy engine is waited for. Sign-in failures and usage limits stop a backend for the rest of the run; an unavailable model stops only that model. See [decision 0007](decisions/0007-model-providers-and-routing.md).

## Agents

`AgentDefinition` (domain) is plain data. `agents.loader` merges built-in TOML, plugins and your files into an `AgentRegistry` (core), which validates plans: unknown or disabled agents, writing by a read-only agent, and scopes outside an agent's paths. The orchestrator gives each run the agent's instructions, its tightened limits and the summaries of tasks it depends on; the executor enforces the agent's paths through `ToolPolicy.agent_scope`, and the verifier flags changes outside them. A run's final report is saved as `TaskRun.summary`; read-only tasks can be checked by `SummaryCheck`. See [decision 0008](decisions/0008-agents.md).

## Memory

`MemoryEntry` (domain) is a note with a kind, an origin, a trust level and an optional source run. `persistence.Session` stores it with an FTS5 index kept in step inside the same transaction. `core.memory` holds the rules: turning a task's words into a quoted search expression (no user text becomes search syntax), scoring by how much of the question a note covers with FTS5 relevance only as a tie-break, weighting by trust and age, requiring two shared words, and fitting a character budget. The orchestrator calls it in two places: after a task is accepted (it writes history, and an objective summary when the last task is done) and when an attempt starts (it recalls notes into `Assignment.memory`, which the prompt shows as information). See [decision 0009](decisions/0009-project-memory.md).

## Planning and reports

A draft is an ordinary read-only task for the project-manager agent with a `SummaryCheck(plan=True)`. The verifier hands its reply to `core.planning.parse_draft`, which extracts the last TOML block, validates it as untrusted input and, with the project folder, checks the files tasks may change. A failure becomes the check's message and the existing rework loop returns it to the agent. `Foreman.draft_plan` returns the plan; nothing is loaded until you confirm and load it. `service.reports` builds a per-objective report from runs and evidence; it reads, never changes. See [decision 0010](decisions/0010-drafted-plans.md).

## Desktop app

`desktop` sits beside `cli` at the top. It may use `service` (and plain data types) and nothing below it, and no other package may import Qt; `import-linter` enforces both. A page builds widgets and calls the service. It decides nothing. `service.delivery` reads what a task changed and, on request, adds a finished objective's work to the user's branch ([decision 0014](decisions/0014-home-and-adding-work.md)).

- **Engine thread:** the service is asyncio-based, so one background thread owns an event loop. `Engine.run` hands it work and the result returns to the window's thread as a Qt signal. Cancelling and closing are clean; callers see asyncio's `CancelledError`.
- **Context:** each page gets the service, the engine thread, the prompts and a registry of its controls. `Context.guard` turns a refusal into a message and a bug into a generic message plus a log entry; `NeedsFirstError` is plain guidance ("select a task first").
- **Prompts and forms:** every question is a `FormDialog` described by data (fields and buttons), shown through a `Prompts` object. Tests replace `Prompts` with one that answers from a script and fails on any question nobody expected.
- **Staying current:** the window checks the newest event number once a second and refreshes the visible page when it changes, which also catches work done by another process.
- **Settings and agents apply at once:** `Foreman.apply_settings` and `AgentRegistry.replace` update the parts that hold them, so saved changes affect the next attempt without a restart. Logging level is the exception.

See [decision 0011](decisions/0011-desktop-app.md).

## Safety

`security.commands` classifies a command from its words; `core.approvals` records questions and answers; the verifier asks both at the moment of running and pauses the task (`AWAITING_APPROVAL`) rather than running anything unapproved. `core.rollback` and `Worktrees.move_integration` undo accepted work on Foreman's branches. `tools.sandbox` builds the `docker run` command; `tools.privileges` reports administrator rights. `persistence.Session` extends a digest chain with every event. See [decision 0012](decisions/0012-permissions-and-rollback.md).

## Packaging

`packaging/` builds an installer package (wheel, pinned versions, PowerShell scripts) and a PyInstaller folder. `tools.frozen` holds the only differences a standalone build needs, and `service.doctor` reports what a computer has. See [decision 0013](decisions/0013-packaging.md) and the [install guide](install.md).

## Later phases (planned)

- **Extensions:** tools and workflow types through entry points. Provider and agent plugins exist now ([guide](plugins.md)).
