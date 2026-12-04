# Security

## In place now

**Your project**

- Work happens in separate git worktrees. Your branch and checkout change only when you ask for accepted work to be added in the desktop app; that is refused over uncommitted changes, conflicts or an untracked file in the way, and the earlier position is kept under `refs/foreman/before-add/`.
- Only the exact commit that was verified can be accepted.
- Changes outside a task's scope, links, submodules and deleted tests need your explicit acceptance.
- Git hooks and file-system monitors are disabled for Foreman's git commands.
- A worktree's `.git` pointer is validated before use.
- Worktrees with uncommitted files are not deleted.

**Commands**

- A plan's commands are shown before it is loaded.
- They run without a shell. Batch files refuse arguments containing shell characters.
- Programs given by name are found on `PATH` only, never in the project folder.
- Child processes receive an allowlisted environment, without your API key variables.
- Timeouts end the whole process tree.

**Permission to run commands**

- A check's command runs only if that exact program and arguments were approved for the project; in supervised mode, for that attempt. The approval is checked at the moment of running, not only when the plan is loaded.
- Shells, script hosts, download and remote tools, system installers, rights elevation, tools that change Windows, deleting commands, wrappers that hide what runs, network-share programs and `git push`, `clone`, `config` and `-c` are refused and never run.
- Package installs need approval and are marked.
- Foreman refuses to run engines or checks while holding administrator rights.

**Changes**

- A change that appears to write a credential into a file needs your explicit acceptance.
- Rollback moves only Foreman's own branches and keeps the previous position.

**Sandbox (optional)**

- `docker run` with no network, all capabilities dropped, no new privileges, a read-only root, an unprivileged user, process, memory and CPU limits, and a read-only mount of the work copied into a temporary folder. Images are never pulled automatically. If Docker itself fails, the task is blocked rather than blamed.

**The log**

- Each event is chained to the one before with SHA-256, so editing or removing an earlier event is detected by `foreman log verify`.

**Claude Code**

- It runs as the installed, unmodified program. Foreman never reads or stores its credentials.
- A project's content goes to Anthropic only after `project allow`. That includes file contents Claude reads, the task, the objective, and output from failed checks.
- Your user and project settings, hooks, MCP servers, skills and CLAUDE.md files are not loaded. API key and proxy variables are not passed on.
- Only file tools are offered: no commands, web access or sub-agents.
- Every tool use needs approval from Foreman's hook. Refused: anything outside the worktree, writes outside the task's scope, files that look like credentials, and `.git`, `.claude` and `.mcp.json`.
- Searching is refused in a folder that contains a credential-like file.
- If the hook fails to start or crashes, the tool is blocked.
- An attempt stops at once if the program starts with different permissions or tools, or is not using the subscription.

**Model providers**

- A model never touches the project. It asks, and Foreman checks each request with the same policy as above before performing it. No command or web tool exists.
- Search is literal text, results are bounded, and links leading outside the worktree are not followed.
- Each backend needs `project allow`, including on fallback. `ollama` refuses hosted models; `ollama-cloud` needs its own consent and Ollama must be on this computer.
- API keys are kept in Windows Credential Manager under provider and server name. Changing an address in settings does not send the old key there.
- Keys are never accepted as command-line arguments and are redacted from logs, errors and saved conversations.
- Plain http is refused except to this computer. Redirects are not followed and proxy variables are ignored.

**Agents**

- An agent's writable paths are intersected with the task's scope, in the tool policy and again when the work is verified. A task cannot grant an agent more than its definition allows, and `security` and `reviewer` cannot write at all.
- Agent limits can only lower the global turn and time limits.
- Your own agent files are data (TOML), loaded with size limits; values from a bad file are not echoed in messages.

**Desktop app**

- It adds no way to do anything the command line cannot: each button calls the same service method, with the same checks.
- Every command in a plan is shown before the plan is loaded, whether it came from a file or from an agent.
- Keys are typed into a masked field, passed straight to Credential Manager and never displayed or logged. Deleting a key, removing a provider, forgetting a note, cancelling a task and removing agent changes ask first.
- Saving settings keeps the old `config.toml` as `config.toml.bak`; a change to an agent that would not load is undone.
- Text from commands and agents has terminal control characters removed before it is shown.

**Drafted plans**

- A plan written by a model is untrusted input. It is validated like a file you wrote, and then also: check commands may not run shells, download tools or other programs on a short deny list, and must name programs that exist on this computer.
- You are shown the plan and its commands and asked before it is saved or loaded. `--yes` skips the question and is for plans you will read yourself.
- This is a guard against a plan steered by text in the project. It is not a sandbox: a program not on the list still runs with your rights when a check runs.
- Commands are never executed to validate a plan.

**Memory**

- Notes are shown to models as information, with their source and trust, never as instructions.
- Only notes Foreman recorded from accepted work, or that you wrote or approved, are recalled. Anything merely proposed is held back until you approve it.
- Search text is built from quoted words only, so a task description cannot inject search syntax.
- Recognised secrets are removed before a note is stored.

**Records and secrets**

- Logs, command output, failure messages and review notes are redacted.
- Events and evidence are append-only inside the database.
- Terminal control characters are removed from displayed text.
- Autonomous mode is refused.

## Limits you should know

- **Without the sandbox, a check runs project code with your full user rights**, including code a model has just written, before you review it. It can read your files, including credential files, and reach the network. Approval is about the command, not what the code it runs does: allowing `pytest` allows whatever the tests contain.
- The command policy goes by names and arguments. A program renamed, or a script run by an allowed interpreter, is not recognised. It prevents mistakes and obvious tricks, not a determined attacker.
- The Docker sandbox was tried with one image (`python:3.12-slim`) on Docker 29.8. It relies on Docker and its virtual machine for the boundary; Foreman does not verify them.
- The log chain detects edits by anyone who does not recompute the whole chain, and not removal of the newest events.
- Secret detection looks for known token formats and literal values given to secret-sounding names; others pass.
- Credential files are recognised by name. A secret committed in an ordinary file can be read by an engine and sent to its provider.
- A server on this computer may itself forward your data elsewhere, for example a local proxy or router. Foreman cannot see that.
- Any program running as you can read Foreman's entries in Credential Manager.
- Provider plugins run with Foreman's full rights.
- Saved conversations under the data folder contain project file contents, with recognised secrets removed.
- Claude Code keeps its own session history, including file contents, under `~/.claude/projects`.
- The Claude Code restrictions are verified with version 2.1.332. Run the tests after updating it.
- Claude Code reports its permissions and tools only after starting, so a mismatch is stopped at once, not prevented.
- A repository's local git configuration is trusted. Filter programs configured there run when Foreman checks files out or commits them.
- Scopes are checked after the fact, from git. A process can write elsewhere on disk, and changes to ignored files are not reported.
- A process started in the first instant of a command could escape its job object.
- Redaction is best effort. A secret in an unknown, unregistered format passes through. Objective and task descriptions are stored as you wrote them, and `print` and crash tracebacks are not redacted.
- The append-only rules stop Foreman's own code from rewriting history, not someone editing the database file.
- Agent instructions are guidance to a model, not a guarantee. Enforcement comes from the file policy and verification, not from the prompt. A `mentions` check proves only that words appear in a report.
- A history note includes the agent's own report. Work you accept can carry a wrong or misleading statement into later tasks' instructions; notes say where they came from, and `foreman memory forget` removes one. Memory is not append-only.
- Nothing here protects a computer that is already compromised: malware running as you can read, change and approve whatever you can.

## Rules for later phases

| Rule | Phase |
|---|---|
| Autonomous mode (accepting work without review) stays off until a design is agreed | later |

Approvals and worktrees reduce accidents but do not contain a hostile program. Only the container, or a separate account, provides that boundary.
