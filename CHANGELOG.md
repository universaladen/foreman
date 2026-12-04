# Changelog

Notable changes to Foreman. Versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Changed (desktop redesign)

- The app opens on **Home**: type the change, approve the plan, watch, review the difference. **History** lists past changes. The eight earlier screens are behind **Show advanced**.
- Tables no longer stripe rows, and unavailable buttons are drawn as unavailable.

### Added (desktop redesign)

- **Approve and add to my project** and **Add to my project**: put accepted work on the branch you have checked out. Refused, changing nothing, on uncommitted changes, conflicts, a detached or Foreman branch, an unfinished merge, or a branch without the commit the work started from. The previous position is kept under `refs/foreman/before-add/`.

### Added (Phase 10: release)

- An installer package (`install.ps1`, `uninstall.ps1`, pinned library versions) and a standalone build with Python included, both built by `packaging\build-release.ps1`.
- `packaging\verify-release.ps1`: installs and runs both packages with empty user folders.
- `foreman doctor`: what this computer has, what is optional and what is missing.
- `foreman-desktop --check-start`: open the window and close again, for checking an install.
- An [install guide](docs/install.md).
- The Apache License 2.0, included in both packages.

### Fixed during Phase 10 testing

- The install and uninstall scripts failed to find the Start menu in a profile that did not have the folder yet.

### Added (Phase 9: security, permissions, rollback)

- A command policy: dangerous programs refused, package installs marked, and approval of each exact command per project (per attempt when supervised), enforced when checks run. Tasks wait in `awaiting_approval`.
- `foreman approval list|approve|deny|revoke`, `rollback`, `log verify`, `project sandbox`.
- Rollback on Foreman's own branches, with the previous position kept and `git revert` shown for your branches.
- Optional Docker sandbox for checks.
- Changes that add credentials are flagged and need explicit acceptance.
- Refusal to run engines or checks with administrator rights (`[safety]`).
- A SHA-256 chain over the activity log. Database migration 3.
- Desktop controls for all of the above.

### Changed (Phase 9)

- Loading a plan records approval of its commands. Objectives loaded before this ask on first use.
- Plans whose checks use refused programs are rejected.

### Added (Phase 8: desktop app)

- `foreman-desktop`: a PySide6 app with eight screens (Dashboard, Projects, Agents, Models, Workflow, Live activity, Memory, Settings) that uses the same service layer as the command line.
- Slow operations run on a background asyncio thread and report back through signals; the window follows changes made from other processes.
- A dialog that shows every command in a plan before it is loaded, for plans from files and from agents.
- Service additions the screens needed: saving settings (`config.toml`, with a `.bak` of the old file) and applying them at once, per-agent override files written and applied at once, stopping an agent's running tasks, an overview for the dashboard, checking every engine, naming the task an event is about.
- Light and dark appearance follow Windows.
- A test that fails if the app has a control no test has pressed.
- Dependency: PySide6.

### Changed (Phase 8)

- Report text and control-character stripping moved out of the command-line package so both front ends share them.
- A new import rule keeps Qt out of everything except the desktop package.

### Fixed during Phase 8 testing

- Stopping a background run was reported as a failure, because `concurrent.futures` and `asyncio` have different cancellation errors.
- Going to the screen you were already on did not refresh it.
- Guidance such as "select a task first" was shown as "something went wrong".
- Drafting a plan before allowing an engine said the task was "ready"; it now says to allow an engine first.
- Secondary text was almost invisible in dark mode.
- The background thread's event loop was never closed.

### Added (Phase 7: workflows)

- `foreman plan draft PROJECT GOAL`: the project-manager agent drafts a plan as a read-only task. The reply is validated and, if unusable, returned to the agent with the reasons (format, agents and their paths, missing programs, shells and downloaders, nonexistent paths, command-only checks on tasks that change nothing).
- `plan = true` checks, and `foreman report [OBJECTIVE] [--out FILE]`.
- The drafting task is told this computer's platform and which common programs exist.

### Added (Phase 6: project memory)

- A `memories` table with a full-text index (SQLite FTS5), added by migration 2.
- Accepted work is recorded in the same transaction that accepts it; finishing an objective records a summary. Recognised secrets are removed first.
- Before each attempt, notes matching the task are added to the instructions within a size budget, as information and not instructions. Which notes were given is logged as `memory.recalled`.
- Entries only proposed (not verified or approved) are never recalled.
- `foreman memory add|list|search|show|approve|forget` and a `[memory]` setting.

### Added (Phase 5: agents)

- Nine specialist agents (architect, project manager, research, coding, debugging, testing, documentation, security, reviewer) defined as TOML: instructions, allowed actions, writable paths, model preferences, limits.
- Agent files in the data folder adjust or add agents; the `foreman.agents` entry point adds more. Problems with a file are listed and never disable a built-in agent.
- An agent's paths are enforced at run time (tool policy and verification) and checked when a plan is loaded.
- Agents' written reports are stored per run, shown in `task show`, and passed to dependent tasks as context.
- `mentions` checks so read-only tasks can be verified from the report.
- `foreman agent list|show|export`.

### Changed (Phase 5)

- Engine order is settings routing, then the agent's preferences, then the default.
- Agent turn and time limits can only tighten the global ones.

### Added (Phase 4: model providers)

- Adapters for OpenAI-compatible services, the Claude API and Ollama, with built-in presets and provider plugins.
- A tool loop run by Foreman, with file tools under the task's policy, resumable conversations and context trimming.
- Ordered routing per agent, with consent-aware fallback and the reason recorded on each run.
- API keys in Windows Credential Manager, bound to provider and server.
- `foreman provider list|models|set-key|delete-key`, `route`, `usage`, `run --using` and checks for any backend.
- Brief retries with backoff, and optional cost estimates from prices you enter.
- Dependencies: httpx and keyring.

### Changed

- `foreman run` no longer requires Claude Code to be signed in. It exits with an error if a ready task has no usable engine.
- A sign-in failure blocks a task only when no other engine can take it.
- An unavailable model pauses that model rather than the whole backend.

### Added (Phase 3: Claude Code)

- Claude Code executor: restricted, deny-by-default sessions with a blocking permission hook, streamed progress, redacted transcripts, usage figures and session resume.
- `foreman run`, `foreman backend check [--live]` and `foreman project allow|deny`.
- Per-project consent before content is sent to an engine.
- Retry feedback, cancellation of a running attempt, and a session limit shared between processes.
- `[claude]` settings for model and turn limit.
- Tests that drive the installed program against a local stand-in API.

### Changed

- Usage limits and outages no longer count against a task's attempts, and pause the engine.
- `foreman task cancel` can stop a running automatic attempt.

### Known issue

- No task has yet run on a real Claude subscription.

### Fixed during Phase 3 testing

- Usage reported during an attempt was overwritten when the attempt finished.

### Added (Phase 2: orchestration core)

- The `foreman` command: projects, plans, status, task start, submit, sign-off, review, cancel, retry, recovery and the activity log.
- TOML plan files with dependencies, file scopes and acceptance checks.
- Task state machine and the completion rule.
- SQLite storage with migrations and an append-only event log and evidence.
- An isolated git worktree per task and an integration branch per objective.
- Verification of the exact submitted commit in a disposable checkout.
- Process runner with an allowlisted environment, timeouts, process-tree cleanup and redacted output.
- Orchestrator, scheduler and executor contract, with per-task locks and crash recovery.

### Changed

- `DiffReport` records base and head commits. `ReviewResult` can record your acceptance of flagged changes. The agent name `user` is reserved.

### Fixed during Phase 2 testing and review

- Database queries used a parameter style that Python 3.12 deprecates.
- Loading a plan logged some state changes twice.
- A read-only task could keep earlier unwanted changes on later attempts.
- Suggested next commands did not always include `--accept-flagged`.

### Added (Phase 1: foundation)

- Python 3.12 project managed by uv, with Ruff, strict mypy, pytest, coverage and import-linter.
- Domain models: projects, objectives, milestones, tasks, acceptance checks, runs, evidence, approvals, memory entries, agent definitions, backend descriptions, events and errors.
- Validation of task file scopes, including Windows-specific path escapes.
- Data location resolution and a validated `config.toml`.
- Secret redaction for logs.
- Structured JSON logging with rotation and per-task context.
- `scripts/check.ps1` to run every quality gate.

### Fixed during Phase 1 testing

- Two redaction patterns took quadratic time; 16,000 characters needed about 9 seconds. Rewritten, with a regression test on 400,000-character hostile inputs.
