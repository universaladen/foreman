# Foreman

A local, multi-agent AI engineering workspace for Windows 11. The goal: you give it an objective, it plans the work, assigns it to agents backed by the AI providers you choose, verifies the results and reports back, within limits you control.

## Status

**All ten phases are built; not everything is proven.** Claude Code and the hosted providers have not completed a real task, and the release packages have not been tried on a second computer.

| Engine | Tested against the real service |
|---|---|
| Ollama (local models) | Yes: real tasks completed with `qwen3.5:4b` |
| Claude Code (Claude plan) | No: no task has run on a real subscription yet. Tested against a local stand-in ([Troubleshooting](#troubleshooting)) |
| Claude API, OpenAI, DeepSeek, Moonshot, Gemini, Qwen | No: no API keys yet. Tested against local stand-ins |

| Works today | Not built yet |
|---|---|
| Projects, objectives, task dependencies | Code-signed programs |
| Plans written as TOML files, or drafted by an agent from a goal | |
| Nine specialist agents with their own instructions and limits | |
| An isolated git worktree per task | |
| Engines run tasks with restricted file access | |
| Routing, fallback, key storage and usage totals | |
| Checks run by Foreman, review, sign-off | |
| Accepted work collected on a separate branch | |
| Project memory: accepted work is remembered and recalled | |
| Crash recovery, cancellation and an activity log | |
| A report on each objective: work, cost, what needs you | |
| A desktop app: ask for a change on one Home screen, with eight advanced screens behind it | |
| Approval before new commands run, rollback, an optional Docker sandbox, a tamper-evident log | |
| An installer package, a standalone build and `foreman doctor` | |

See the [roadmap](docs/roadmap.md).

## Requirements

- Windows 11
- Python 3.12 (the desktop app's Qt libraries, PySide6, are installed with Foreman; they are a large download)
- [uv](https://docs.astral.sh/uv/)
- Git (developed and tested with 2.39.1)
- For automatic tasks, at least one of: Ollama with a model that supports tools; Claude Code 2.1.295 or newer (tested with 2.1.332) signed in with a Claude plan; or a provider API key

## Setup

To install Foreman for everyday use, with an installer or as a standalone folder with Python included, see the [install guide](docs/install.md).

To run it from source, in this folder:

```powershell
uv sync
```

The command is then available as `.venv\Scripts\foreman.exe`, as `foreman` after activating the environment, or as `uv run foreman` from this folder.

## Using it

Your project must be a git repository with at least one commit.

```powershell
uv run foreman project add C:\path\to\your\project --name shop
```

Write a plan (see [examples/plan.toml](examples/plan.toml)), then load it. Foreman shows every command the plan will run and asks before continuing.

```powershell
uv run foreman plan load shop C:\path\to\plan.toml
```

```powershell
uv run foreman status
```

### The desktop app

```powershell
uv run foreman-desktop
```

The window shows the same projects, tasks and notes as the command line, and the two can be used together. It never decides anything itself: every button asks the same service the commands use.

To get a change made, stay on **Home**:

1. Pick your project, or press **Add folder** (it must be a git repository with a commit).
2. Type the change and press **Make a plan**. The first time, Foreman asks whether the engine may read the project.
3. Read the plan, including the commands it will run, and approve it.
4. When the work has been tested, read the difference. **Send back with a note** to have it tried again, or **Approve and add to my project**.

Adding puts the work on the branch you have checked out. It is refused, leaving your project as it was, if you have uncommitted changes, if the two versions conflict, or if your branch lacks the commit the work started from. If your branch has new commits the two are merged, and you are told that the combination was not tested. A plan with several tasks asks you to approve each; nothing reaches your branch until the last.

**History** lists every change you asked for. **Show advanced** reveals the other screens:

| Screen | What you can do there |
|---|---|
| Dashboard | See what is running and what is waiting for you; run ready tasks, stop a run, check which engines are ready |
| Projects | Add a repository, allow engines to see it, load a plan file or have an agent draft one (you read its commands first), read an objective's report |
| Agents | See what each agent may change and which engines it uses; configure it, remove your changes, stop its running tasks |
| Models | Add or remove providers, save or delete API keys, list models, test a connection, make a model an agent's first choice |
| Workflow | A board of every task by state; approve, reject, sign off, retry, cancel or run a task and see its checks, files and history |
| Live activity | Watch events as they happen, filter to one task or to problems, stop a running task |
| Memory | Search what Foreman remembers about a project, add a note, approve or forget one |
| Settings | Limits, memory, default engines, logging; saved changes apply to the next attempt |

Slow work (running tasks, drafting a plan, testing a connection) happens in the background, so the window stays usable. The window looks at the database once a second, so changes made from the command line appear too.

Not built, and said so in the app: milestones and a view of a project's architecture, an autonomous mode, and a terminal (engines edit files; Foreman runs each task's checks itself and shows their output).

### Let an agent draft the plan

Instead of writing the plan yourself, describe the goal:

```powershell
uv run foreman plan draft shop "Add a slugify helper, test it and document it" --out plan.toml
```

The project-manager agent reads your project (read-only, like any agent) and proposes a plan. Foreman checks it before you see it, and sends it back to the agent with the reasons if it fails. It must be valid, use only agents that exist and may change what the task says, name programs that exist on this computer, refuse shells and download tools as check commands, name files or folders that exist in the project, and give any task that changes no files a manual or `mentions` check, since a command cannot judge a review.

You then see the plan and are asked whether to save it. **Read it, especially the commands:** they run on this computer, with your rights, when each task's work is checked. Edit the file if needed, then `plan load` it as usual.

Foreman cannot tell whether a plan is *good*. In testing with a 4B model, validated plans still contained a check that could never pass and a task description that contradicted the goal; both needed a human edit. Treat a draft as a first version.

### Follow an objective

```powershell
uv run foreman run            # attempt every task that is ready
uv run foreman task review TASK --approve
uv run foreman report         # newest objective; or: foreman report OBJECTIVE --out report.md
```

The report lists, for each task, its agent, engines, attempts, time, tokens, files changed, checks, review and the agent's own summary, then what needs you next. Tasks that are independent run in parallel (up to `max_parallel_runs`), and one task that changes files runs at a time per objective.

### Choose who does the work

Out of the box Foreman uses Claude Code. To prefer something else, create `config.toml` in the data folder (see [Configuration](#configuration)). A preference is `backend` or `backend:model`, best first:

```toml
[routing]
default = ["claude-code", "ollama:qwen3.5:4b"]

[routing.agents]
research = ["ollama:qwen3.5:4b"]      # tasks whose agent is "research"
```

Check that a choice works. `--model` or `--live` sends one very small request, which may count toward limits or cost:

```powershell
uv run foreman backend check ollama --model qwen3.5:4b
```

Nothing from a project is sent to an engine until you allow it for that project, local ones included:

```powershell
uv run foreman project allow shop ollama
```

Then run every task that is ready, or name one:

```powershell
uv run foreman run
```

| To | Command |
|---|---|
| See which engine would take a task, and why | `foreman route TASK` |
| Use one engine this time | `foreman run TASK --using ollama:llama3.2` |
| See tokens and estimated cost | `foreman usage` |

Foreman shows what the engine does, checks the result and, on failure, returns the reason to the same session for another attempt. Press Ctrl+C to stop, or run `foreman task cancel TASK` from another window.

While working, an engine can read files in the task's worktree and change only files in the task's scope. It cannot run commands or use the web. See [Security](docs/security.md).

If an engine hits a usage limit, goes down or refuses your sign-in, Foreman moves to the next preference the project allows. Limits and outages do not use up the task's attempts.

### Agents

Each task has an agent. Nine are built in:

| Agent | May change files | Typical use |
|---|---|---|
| `architect` | `docs/` | Design and decisions |
| `project-manager` | `docs/` | Break work into steps |
| `research` | `docs/` | Compare options |
| `coding` | anywhere in the task's scope | Implement |
| `debugging` | anywhere in the task's scope | Find and fix a defect |
| `testing` | test files only | Write and repair tests |
| `documentation` | docs and markdown only | README, guides |
| `security` | nothing (read-only) | Defensive audit |
| `reviewer` | nothing (read-only) | Judge finished work |

```powershell
uv run foreman agent list          # roles, limits, where each came from, preferred engines
uv run foreman agent show testing
uv run foreman agent export coding # a starting point for your own file
```

An agent narrows a task, never widens it: it can write only where **both** the task's scope and the agent's own paths allow. A plan that gives the testing agent `src/` is refused when loaded.

Change an agent, or add one, with a TOML file in `%LOCALAPPDATA%\Foreman\agents` (or `FOREMAN_HOME\agents`). A file named after a built-in agent changes only the fields it sets; any other name defines a new agent:

```toml
# coding.toml
extra_instructions = "Follow our style guide in docs/style.md."
[limits]
max_turns = 20
[[model_preferences]]
backend_id = "ollama"
model = "qwen3.5:4b"
```

The engine order for an agent is: `[routing.agents]` in settings, then the agent's own preferences, then the default. A broken file is reported by `foreman agent list` and the built-in agent keeps working. Agent plugins use the `foreman.agents` entry point ([guide](docs/plugins.md)).

For tasks that only read, the agent's written report can be the evidence. A check of the form `mentions = ["password", "eval"]` passes when the report contains every word (ignoring case):

```toml
[[task.check]]
description = "the audit names the real problems"
mentions = ["password", "eval"]
```

This confirms the topics were addressed. It does **not** confirm the report is correct, so read what the agent wrote before you approve.

### Memory

Foreman remembers each project between runs, in the same database as everything else.

- When work is **accepted**, Foreman records a note: the task, the agent, the files changed and, labelled as the agent's own words, what it reported. When every task of an objective is accepted, it records a short summary of the objective. Rejected or failed attempts are not remembered.
- Before a task starts, Foreman searches the project's notes for ones that match the task's title and description, and adds the best few to the instructions, marked as information and not orders. A note must share at least two of the task's distinctive words, and the total is limited to about 4,000 characters (8 notes).
- Which notes a run was given is logged: `foreman events --task TASK` shows `memory.recalled`.

```powershell
uv run foreman memory add shop "Prices are cents" --text "Prices are integer cents in price_cents." --kind decision
uv run foreman memory list shop
uv run foreman memory search shop stock value
uv run foreman memory show NOTE
uv run foreman memory forget NOTE
```

Notes you add are marked as approved by you and rank first. Entries only *proposed* (not confirmed by you or by Foreman's own observation) are never given to an agent: `foreman memory approve NOTE` confirms one. Secrets that Foreman recognises are removed before anything is stored, but notes contain project details and agent text, so treat the database like the project itself. Turn memory off with `[memory] enabled = false` in `config.toml`.

What this is not: matching is by shared words (with word endings ignored), not by meaning, so a note that uses different words from the task will not be found. Summaries are built by Foreman from what it observed, not written by a model, and agents cannot yet write notes themselves.

### Providers and API keys

```powershell
uv run foreman provider list
```

Save a key. You are asked for it, it is not shown, and it goes to Windows Credential Manager:

```powershell
uv run foreman provider set-key deepseek
```

List the model names to use in your routing:

```powershell
uv run foreman provider models deepseek
```

| Backend | What it is | Needs |
|---|---|---|
| `claude-code` | Claude through your plan | Claude Code sign-in |
| `anthropic` | Claude API | API key |
| `openai`, `deepseek`, `moonshot`, `gemini` | Hosted services | API key |
| `qwen` | Alibaba Model Studio | API key and your workspace's `base_url` |
| `ollama` | Models on this computer | Ollama running |
| `ollama-cloud` | Ollama's hosted models | Ollama signed in |

You can add other compatible services without code; see [Plugins](docs/plugins.md).

Small local models are fast and private but much weaker than the large hosted ones. Foreman's checks catch wrong work only as far as your checks reach.

### Or do it yourself

| Step | Command |
|---|---|
| Create the task's worktree | `foreman task start TASK` |
| Edit files in that worktree, then have them checked | `foreman task submit TASK` |

### Review

| Step | Command |
|---|---|
| See what a task needs, and what happened | `foreman task show TASK` |
| Judge a manual check | `foreman task signoff TASK CHECK --approve` or `--reject` |
| Accept the work | `foreman task review TASK --approve` |
| Send it back | `foreman task review TASK --reject "what is wrong"` |

Also: `task cancel`, `task retry`, `recover` (after a crash) and `events --follow`. Any unambiguous start of an identifier works.

### Where your work ends up

Accepted tasks are collected, in order, on `foreman/<objective>/integration`. Your branch and checkout change only when you press **Add to my project** (or **Approve and add to my project**) in the desktop app. From the command line, merge it yourself:

```powershell
git merge foreman/<objective>/integration
```

Switch away from that branch while Foreman is accepting work into it.

### Safety: approvals, rollback and the sandbox

**Commands.** A check's command runs on your computer only after you allow that exact command for that project. Loading a plan shows every command and records that you allowed them. A command Foreman has not seen allowed pauses the task:

```powershell
uv run foreman approval list
uv run foreman approval approve REQUEST
uv run foreman approval deny REQUEST
uv run foreman approval revoke REQUEST      # ask again next time
```

Shells, script hosts, download and remote-access tools, system installers, tools that change Windows, and file-deleting commands are refused outright, in plans and again when run. Commands that install packages are allowed only with approval and are marked. With `autonomy = "supervised"`, every attempt asks again. Nothing is ever accepted without your review; the `autonomous` level is not available.

**Rollback** undoes accepted work on Foreman's own branches:

```powershell
uv run foreman rollback TASK
```

It moves the objective's branch back to before that task, reopens that task and everything built on it, sets their old branches aside and forgets their memory notes. The old position is kept under `refs/foreman/rollback/`. Rolling back never changes your own branches; if the work is already in one, Foreman shows the `git revert` command.

**Docker sandbox (optional, per project).** Checks run in a Linux container with no network, no extra rights, and a read-only copy of the work. Pull the image yourself first; Foreman never downloads one. Windows-only tools such as `py` are not available inside it.

```powershell
uv run foreman project sandbox shop --docker python:3.12-slim
uv run foreman project sandbox shop --off
```

Changing or removing a sandbox withdraws the commands you allowed for the project. The sandbox has been tried on Docker 29.8 with `python:3.12-slim`; tests for it run only when Docker and that image are present.

**Also:** a change that appears to write a password or key into a file needs your explicit acceptance; Foreman refuses to run engines or checks while it has administrator rights (`[safety] allow_elevated = true` overrides); and `uv run foreman log verify` reports whether the activity log has been altered.

### Writing checks

- Checks run in a **fresh checkout** of the submitted commit. Files ignored by git, such as `.venv` or `node_modules`, are not there. Use commands that set up what they need (`uv run pytest`), or add an earlier check that installs dependencies; a task's checks run in order in the same folder.
- Commands run without a shell, so `&&`, pipes and wildcards are not interpreted.
- `python` means whatever your `PATH` finds first. Name the interpreter you intend.

### Worktrees that remain

Finished tasks remove their worktree. Blocked or cancelled tasks, and any worktree with uncommitted files, are kept for you to inspect. Remove one with `git worktree remove PATH` from your project.

## Troubleshooting

**"Claude Code can't use your Claude subscription" (error 403).** Anthropic refused the request. `backend check` can still report a healthy sign-in, because it only reads the stored login; use `--live` to test it.

1. Check [your billing page](https://claude.ai/settings/billing) for an overdue payment.
2. If billing is in order, sign in again: `claude auth logout`, then `claude auth login`.
3. Run `uv run foreman backend check --live`, then `uv run foreman task retry TASK`.

**Your terminal `claude` behaves differently.** Foreman ignores your Claude Code user settings, so a proxy or router configured there does not apply to Foreman. To keep those settings out of a sign-in too, try `claude --setting-sources project,local auth login` (this form of sign-in has not been tested).

## Configuration

Foreman keeps its data in `%LOCALAPPDATA%\Foreman`. Set `FOREMAN_HOME` to an absolute path to use another folder.

Settings are optional and live in `config.toml` in that folder. These are the defaults:

```toml
autonomy = "semi-autonomous"   # or "supervised"

[limits]
max_parallel_runs = 2          # tasks at once
max_claude_sessions = 1        # shared by every Foreman window
task_max_attempts = 3
run_timeout_minutes = 30       # per automatic attempt

[claude]
# model = "sonnet"             # unset: Claude Code chooses
max_turns = 40

[model_agent]
max_turns = 30                 # replies per attempt for other models

[routing]
default = ["claude-code"]

[safety]
allow_elevated = false         # refuse to run anything with administrator rights

[memory]
enabled = true                 # remember accepted work, recall it for new tasks
budget_chars = 4000            # most note text added to one task
max_entries = 8

[logging]
level = "INFO"
max_file_mb = 10
backup_count = 5
console = true                 # the command line always logs to file only
```

Optional settings per provider, and prices used only to estimate cost:

```toml
[providers.ollama]
context_tokens = 16384         # lower it if the model does not fit your graphics card
think = false                  # true: let models reason first; slower

[providers.qwen]
base_url = "https://YOUR-WORKSPACE.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1"

[prices."deepseek:YOUR-MODEL"]
input_per_million = 0.0        # enter your provider's current price
output_per_million = 0.0
```

Other provider settings: `base_url`, `requires_key`, `max_output_tokens`, `timeout_seconds`, `max_sessions` and, for the Claude API, `workspace_id`. For hosted providers, set `context_tokens` if you want Foreman to manage the size of long conversations.

Claude Code chose an Opus model by default in testing, which uses a plan's limits faster than `sonnet`.

Unknown keys are rejected. With `supervised`, every attempt asks before running commands; `autonomous` is refused. Never put credentials in this file.

## Development

Formatting, lint, types, layer boundaries and tests:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\check.ps1
```

```
src/foreman/
  cli/             the foreman command
  service/         interface shared by the command line and the desktop app
  desktop/         the Qt app: screens, dialogs, and a background engine thread
  providers/       Claude Code and the model provider adapters
  runtime/         the tool loop for plain models
  core/            state machine, plans, verification, routing, orchestrator, scheduler
  persistence/     SQLite and migrations
  workspace/       git worktrees
  tools/           processes, file operations, locks
  observability/   logging
  config/          data locations and settings
  security/        redaction, key storage and the file tool policy
  domain/          data types and their rules, no I/O
```

The Claude Code tests run the installed `claude` program against a local stand-in for the API, with a fake key and an empty configuration folder. They send nothing to Anthropic and are skipped if `claude` is not installed.

## Documentation

- [Installing](docs/install.md)
- [Architecture](docs/architecture.md)
- [Roadmap and progress](docs/roadmap.md)
- [Security](docs/security.md)
- [Plugins](docs/plugins.md)
- [Decision records](docs/decisions/)
- [Changelog](CHANGELOG.md)

## License

Foreman is licensed under the [Apache License 2.0](LICENSE). The libraries it uses keep their own licenses.
