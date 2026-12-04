# GitHub post draft

## Repository "About" box

**Description:**
A local multi-agent AI engineering workspace for Windows: agents plan and write code in isolated git worktrees, Foreman verifies it, and nothing is accepted without your review.

**Topics:**
`ai-agents` `multi-agent` `llm` `ollama` `claude-code` `developer-tools` `python` `pyside6` `windows` `local-first`

---

## The post

# Foreman: AI agents that do the work, with you in charge

Foreman is a local AI engineering workspace for Windows 11. You describe a goal, an agent drafts a plan, specialist agents carry out the tasks in isolated git worktrees, Foreman checks the results itself, and you decide what gets accepted.

The idea behind it: **don't trust what a model says it did.** Changes are read from git, checks are run by Foreman, and "done" requires evidence plus your review.

### What it does

- **Plan from a goal.** The project-manager agent reads your repository and proposes tasks with dependencies and checks. The plan is validated, and you read it before anything runs.
- **Nine specialist agents:** architect, project manager, research, coding, debugging, testing, documentation, security and reviewer. Each has its own instructions and its own limits on which files it may change.
- **Your choice of model:** Ollama, Claude Code, the Claude API, OpenAI, DeepSeek, Moonshot, Gemini, Qwen, or any OpenAI-compatible server. You set the order of preference.
- **Isolation by default.** Every task gets its own git worktree. Accepted work collects on a separate branch that you merge when you want to.
- **Project memory.** Accepted work is remembered and recalled for later tasks.
- **Command line and desktop app**, both on the same service layer.

### Safety

- Nothing from a project is sent to an engine until you allow it.
- A new check command needs your approval before it runs. Shells, download tools, system installers and similar are refused.
- Changes outside a task's scope, deleted tests, and anything that looks like a newly written password or key need explicit acceptance.
- Your branch changes only when you press the button to add accepted work; rollback never changes it.
- Optional Docker sandbox for checks: no network, no extra privileges, read-only copy of the work.
- API keys are stored in Windows Credential Manager.
- Tamper-evident activity log.

**This is not a sandbox by default.** Without the Docker option, a check runs project code with your rights. Read the [security notes](security.md) before pointing it at anything you care about.

### Quick start

Requirements: Windows 11, Git, and at least one model (for example [Ollama](https://ollama.com) with a model that supports tools). From source you also need Python 3.12 and [uv](https://docs.astral.sh/uv/).

You can also build an installer package (needs uv) or a standalone folder with Python included; see the [install guide](install.md).

```powershell
git clone https://github.com/universaladen/foreman.git
cd foreman
uv sync
uv run foreman doctor
```

Choose a model in `%LOCALAPPDATA%\Foreman\config.toml`:

```toml
[routing]
default = ["ollama:qwen3.5:4b"]
```

Then give it a job:

```powershell
uv run foreman project add C:\path\to\your\repo --name shop
uv run foreman project allow shop ollama
uv run foreman plan draft shop "Add a slugify helper, test it and document it" --out plan.toml
```

Read `plan.toml`, then:

```powershell
uv run foreman plan load shop plan.toml
uv run foreman run
uv run foreman status
uv run foreman task show TASK
uv run foreman task review TASK --approve
uv run foreman report
```

Prefer a window?

```powershell
uv run foreman-desktop
```

### What has actually been proven

| Engine or feature | Status |
|---|---|
| Ollama (local models) | Real tasks and a full objective completed with `qwen3.5:4b` |
| Docker sandbox | Tried on Docker 29.8 with `python:3.12-slim` |
| Installer and standalone builds | Passed an install-and-run check with empty user folders on the development PC; not yet tried on another computer |
| Claude Code integration | Built and tested against a local stand-in; no successful live task yet |
| Claude API, OpenAI, DeepSeek, Moonshot, Gemini, Qwen | Tested against local stand-ins only; not yet tried with real keys |

The test suite has over 1,000 tests with about 96% coverage.

### Honest limitations

- Windows only.
- Every task needs your review. There is no fully autonomous mode.
- Small local models make weak plans. Drafts have contained checks that could never pass. Read them.
- Memory recall matches shared words, not meaning.
- One task that writes files runs at a time per objective.
- The built programs are not code-signed, so Windows or antivirus software may warn about them.
- Agent plugins do not work in the standalone build.

### Architecture

Layered Python with enforced import boundaries: the CLI and desktop app talk only to a service layer; orchestration is a deterministic state machine; providers are plugins. See [architecture](architecture.md), the [decision records](decisions/) and the [roadmap](roadmap.md).

### License

[Apache License 2.0](../LICENSE). The libraries Foreman uses keep their own licenses.

### Contributing

Issues and pull requests are welcome, especially reports from running it with hosted providers or other local models. Run the full checks before opening a pull request:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\check.ps1
```
