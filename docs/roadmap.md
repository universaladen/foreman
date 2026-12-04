# Roadmap and progress

A minimum safety floor (scrubbed environment, worktrees, restricted mode, execution log) is built in Phases 2 and 3, before any agent can change files.

| Phase | Delivers | Done when | Status |
|---|---|---|---|
| 1 Foundation | Project, tooling, domain models, config, logging, docs | Tests, lint and type check pass; boundaries enforced | **Done** (2026-12-01) |
| 2 Orchestration core | Database, task graph, state machine, queue, events, CLI | A graph survives a forced restart and resumes | **Done** (2026-12-01) |
| 3 Claude Code | Sessions, streaming, cancel, resume, permission handler | A real Pro-authenticated task edits a sample repo and is verified | **Built; exit criterion not met** (no live task yet) |
| 4 Providers | Router, tool loop, Ollama, API providers, credential storage | Contract tests pass; Ollama passes live; others once keys are added | **Done for Ollama**; hosted providers untested live |
| 5 Agents | Registry, nine agents (including Reviewer) | Each completes a representative task | **Done with Ollama**; Claude and hosted providers untested live |
| 6 Memory | Store, retrieval, summaries | Relevant context retrieved after restart | **Done with Ollama**; recall is by shared words, not meaning |
| 7 Workflows | Planning, dependencies, parallelism, verification, reports | An objective runs end to end from the CLI | **Done with Ollama**; drafted plans need a human read |
| 8 Desktop | All eight screens | Every control performs a real action | **Done**; looks checked by eye, not by a designer |
| 9 Security | Policies, approvals, rollback, Docker runner | Adversarial tests pass | **Done**, including the sandbox on a real Docker daemon |
| 10 Release | Integration tests, packaging, install guide | Installs and runs on a clean profile | **Done with empty user folders** on the development PC; no second computer tried |

## After the ten phases: desktop redesign (2026-12-04)

- Home and History added; earlier screens behind "Show advanced"; accepted work can be added to your branch from the app ([decision 0014](decisions/0014-home-and-adding-work.md)).
- Checked by tests that drive the real widgets with a stand-in engine, and by screenshots in dark and light palettes. The new flow has not been tried with a live model.

## Phase 10 report

- 1068 tests pass, coverage 96.2%, format, lint, types and import boundaries clean (17 minutes).
- Chosen by the user: both an installer package and a standalone program.
- Built: `packaging\build-release.ps1`, `install.ps1`, `uninstall.ps1`, a PyInstaller build (141 MB folder), `foreman doctor`, an [install guide](install.md) and `packaging\verify-release.ps1`.
- `verify-release.ps1` passed for both packages with new, empty user folders and no git identity (2026-12-03): add a project, load a plan, do the work by hand, verify, review, report, memory, log check, rollback, start and close the desktop app. The installer's Start menu shortcut was created and removed, uninstalling kept the data, and the standalone safety hook allowed, denied and blocked as it should.
- Live with the standalone build and `qwen3.5:4b`: one single-task objective, drafted by hand, completed on its first attempt, passed its check, was accepted and reported; the checkout was unchanged.
- Found and fixed while testing: both scripts got an empty Start menu path in a profile without that folder.
- **Not done or not proven:** a different or fresh computer; uv downloading Python; the `PATH` change; SmartScreen and antivirus reactions; code signing; updating over an older version with existing data; agent plugins in the standalone build (not supported). Claude Code and the hosted providers remain untested live.

## Phase 9 report

- 1060 tests pass, coverage 96.2%, lint, types and import boundaries clean.
- Chosen by the user: every task is reviewed; each exact command is approved once per project (every attempt when supervised), with dangerous programs refused; rollback changes only Foreman's branches; the Docker sandbox is optional per project.
- Built: the command policy, approvals enforced where checks run, `rollback`, a Docker sandbox, flags for credentials added by a change, a refusal to run anything with administrator rights, a SHA-256 chain over the log, and the matching commands and desktop controls.
- Adversarial tests include disguised program names, `git -c`, network-share programs, a refused command slipped into the database, an approval reused for a different command or project, a change line disguised as a diff header, edits to the log, image names carrying options, and rollback with the branch checked out or work in progress. A merged change was undone with the revert command Foreman printed.
- Found and fixed while testing: the log redactor flagged 7 of 8 ordinary code lines as secrets, so changes get a stricter check; an unreachable Docker daemon was read as a failed check; a reopened task would have reused its old branch and brought undone work back (prevented in the design).
- Sandbox live on Docker 29.8 with `python:3.12-slim` (2026-12-03): inside a real container there was no network (the same check connects on this computer), the mount and root were read-only, the user unprivileged with no capabilities, memory and process limits set, files written inside never reached the disk, an overrunning check was stopped and its container removed, and a missing image blocked the task without a download.
- **Not done or not proven:** only one image and Docker version were tried, and stopping a run by cancelling it was not tried live; nothing was tried while actually running with administrator rights (the check is simulated); the command policy judges names and arguments, not behaviour; the log chain does not detect removal of the newest events; autonomous mode does not exist. None of this protects a computer that is already compromised.

## Phase 8 report

- 923 tests pass (922 in the full run plus the one that failed because the machine was overloaded, which passes alone in 12 seconds); coverage 96.5%; lint, types and import boundaries clean. 135 of the tests drive the real windows headlessly.
- Eight screens in the order of the brief: Dashboard, Projects, Agents, Models, Workflow, Live activity, Memory, Settings. 41 controls, each registered by name; a test fails if any control has not been pressed by some test, so a decorative button cannot be added unnoticed.
- The window runs on top of the same service layer as the command line. The import linter now stops anything but `foreman.desktop` from importing Qt, and stops the desktop package reaching below the service.
- Looked at on screen: every page rendered with real fonts and read; the Dashboard also on the real Windows display, which is in dark mode.
- Bugs found by the tests or by looking: stopping a run was shown as a failure (two different cancellation exceptions); navigating to the current screen did not refresh it; "select a task first" was shown as "something went wrong"; a drafted plan with no engine allowed said only that the task was "ready"; secondary text was nearly invisible in dark mode (now checked against the WCAG AA contrast ratio); the background thread's event loop was not closed.
- **Not done or not proven:** nobody has clicked through it with a mouse on the real display except the first screen's launch; no high-DPI, small-screen or screen-reader testing; no designer review. Not built, and said so in the app: milestones, a project architecture view, autonomy levels, command permissions, approval requests, rollback and a terminal.
## Phase 7 report

- 752 tests pass, coverage 97%, lint, types and import boundaries clean.
- Dependencies, parallel scheduling and verification already existed from Phases 2 and 3. New: `plan draft` (an agent proposes a plan, Foreman validates it and returns problems to the agent), and `report`.
- Live on this computer with `qwen3.5:4b`, one objective from the command line: drafted from a plain-English goal, read and corrected by me, loaded, run as four tasks (coding, testing, documentation, reviewer), each reviewed by me and accepted on its first attempt, then reported. 4 of 4 tasks done, 24,494 input tokens, 34 seconds of work, and the feature passes its tests on the integration branch. The reviewer was given notes from the earlier tasks by memory.
- **The drafted plans were not good enough to load unread.** Three live drafts:
  1. Valid, but described the wrong behaviour (joined words with spaces and added `!`), and used `grep`, `pytest` and a made-up flag, none of which work here.
  2. Better, but its file paths pointed at folders that do not exist.
  3. Valid paths and real programs after two rework rounds, but one check could never pass and the reviewer's check was `sys.exit(0)`, a rubber stamp.
  Each failure led to a validation rule (programs exist, paths exist, no command-only checks on read-only tasks, shells and downloaders refused). I fixed the rest by hand in the plan file. Rules catch structure and safety, not correctness.
- Bugs found by the new tests: the fence parser mispaired code blocks; the report opened a database read inside a read.
- Fixed from the live output: the report collapsed double spaces in quoted code.
- **Not done:** automatic acceptance of work (every task still needs your review; that is Phase 9's approval policy); anything that judges whether a plan or a check is meaningful; drafting with Claude Code or hosted providers; more than one writing task at a time per objective.

## Phase 6 report

- 696 tests pass, coverage 97%, lint, types and import boundaries clean.
- Live on this computer, `qwen3.5:4b`, two identical projects and the same task, where the project's price field (`price_cents`) appeared only in a note and in a check script kept outside the repository. The note was written by one process and recalled by a later one.
  - With the note: passed on the first attempt, 6,702 input tokens. The run log records the note it was given.
  - Without it: blocked after three attempts (about 50,700 input tokens), guessing `price` and `unit_price`.
- One test run is an illustration, not a measurement. An earlier version of this comparison was invalid, because the acceptance check listed in the prompt revealed the field name; it was redesigned.
- Found and fixed while testing: FTS5 relevance scores are near zero on small projects, so ranking now rests on how much of the task a note covers; the objective's text was matching unrelated tasks, so recall uses the task's own title and description.
- **Not done:** recall by meaning (a note using different words from the task is not found); agents writing their own notes (the held-back "proposed" trust level exists for it but nothing creates such notes yet); model-written summaries; trimming old notes automatically; any test with Claude Code or hosted providers.

## Phase 5 report

- 663 tests pass, coverage 97%, lint, types and import boundaries clean.
- Live on this computer, one objective with nine tasks, one per agent, using local models (`qwen3.5:4b`; `llama3.2` for security): every agent completed its task and each was accepted by me after reading the result. Accepted work was integrated on its own branch.
- Enforcement seen live: the testing agent stayed in `test_inventory.py`; a plan giving it `src/` was refused; the reviewer and auditor changed no files; the reviewer's output showed the password redacted.
- Weaknesses seen live, from small models, not from Foreman:
  - The first security audit passed the `mentions` check yet was wrong (invented findings, wrong function). I rejected it; a later attempt was blocked, then retried by hand, and the final audit found the two real problems plus one false alarm and wrong line numbers. A `mentions` check proves coverage, not correctness.
  - The design task needed three attempts because the model kept the wrong function name despite feedback.
- Ollama stopped twice mid-run; Foreman treated it as unavailable and did not use up attempts.
- **Not done:** nothing run through Claude Code or a hosted provider. Quality with stronger models is unmeasured. Agents do not yet choose their own tasks; plans are still written by you or an AI.

## Phase 4 report

- 608 tests pass. Contract tests run each adapter against a local stand-in that follows its documented format.
- Live on this computer with `qwen3.5:4b`: a bug fix and a two-file feature both passed their checks on the first attempt (3,191 and 4,885 input tokens; 7 and 9 seconds). These were very small tasks.
- Windows Credential Manager: a test value was saved, read back and deleted.
- **Not done:** no request to the Claude API, OpenAI, DeepSeek, Moonshot, Gemini or Qwen. To prove one: `foreman provider set-key NAME`, then `foreman backend check NAME --model MODEL`.
- Not exercised live: fallback between two real services, and `ollama-cloud`.
- Not included: streaming replies, a native Gemini adapter, an API key option for Claude Code itself (use the `anthropic` backend), and waiting out a long usage limit.

## Phase 3 report

- The implementation is complete and tested against the installed Claude Code 2.1.332, with a local stand-in replacing the model. 453 tests pass, coverage 96.6%, also from a fresh environment.
- **Not done:** a successful task on a real Claude subscription.
- A refused sign-in is handled as designed: one attempt, task blocked with the reason, engine paused, checkout untouched.

To close the phase, with a working Claude sign-in:

1. `uv run foreman backend check --live`
2. Run a small task with `uv run foreman run TASK` on a sample project, then review and accept it.

Still unverified until then: the model following the prompt, and how a real plan usage limit is reported.

Not included: approval of individual actions (Phase 9), command tools for Claude, and waiting out a usage limit automatically.

## Phase 2 report

- 325 tests pass; coverage 97.5%. Ruff, strict mypy and three import contracts pass, also from a fresh environment.
- Exit criterion met: tests kill the engine process mid-attempt and mid-check, restart, and finish the graph.
- A hand-driven command-line session on a sample repository rejected broken work, accepted the fix on the integration branch and left the checkout unchanged.
- The restart and scheduler tests use scripted executors. No AI engine exists yet.
- Brought forward from later phases: worktrees, checkpoints and verification, because no agent should edit files without them.
- Not included: running tasks automatically from the command line (needs an executor), and automated review (needs agents).

## Phase 1 report

- 161 tests passed; coverage 99%.
- A deliberately forbidden import broke the import contracts, so they are effective.
- Found and fixed: redaction patterns that would have stalled on long output.
- Deferred on purpose: PySide6 is installed in Phase 8, when code first uses it.

## Carried into Phase 5 (done)

- Agent definitions with their own instructions and tools; today every agent differs only in name and routing.
- Routing preferences move into, or alongside, agent definitions.
