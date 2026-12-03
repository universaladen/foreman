# 0006: Enforce permissions with a blocking hook over a deny-by-default session

Status: accepted, 2026-12-01

## Context

Claude Code runs its own tool loop, so Foreman cannot intercept tool calls in its own code. The options were a permission prompt tool (an MCP server), the SDK control protocol, or a `PreToolUse` hook.

## Decision

Launch with `--restricted --strict-mcp-config --disable-slash-commands --permission-mode dontAsk --permission-prompts none`, only the file tools the task needs, and a hook passed through `--settings` with `onFailure: block`. The hook runs Foreman's policy in a separate isolated Python process and answers allow or deny. Verify the launch from the program's first message and stop if it differs. Require Claude Code 2.1.295 or later.

No command or web tools are offered. Foreman runs the checks.

## Evidence

Tests run the installed program (2.1.332) against a local stand-in for the API and show: edits inside the scope succeed; writes and reads outside it, secret files, configuration files and unrequested tools are refused; a hook that cannot start blocks everything; project and personal settings and CLAUDE.md are not loaded.

## Consequences

- Without approval from the hook nothing happens, so failures are safe.
- Scope is enforced before a change, in addition to the check after it.
- Claude cannot run tests while working; it learns of failures on the next attempt, which uses more of the plan.
- Project conventions in CLAUDE.md are not applied automatically. Claude can read the file.
- Interactive approval of individual actions is not possible yet (Phase 9).
