"""Carry out a task with Claude Code.

Safety rests on several independent layers, each verified against the installed
program:

- ``--restricted`` loads no user or project settings, hooks or CLAUDE.md, offers
  no command or web tools, and confines file tools to the working folder;
- only the file tools the task needs are offered, and no MCP servers;
- ``dontAsk`` refuses every tool use that Foreman's hook does not approve;
- the hook approves only paths the task's policy allows.
"""

import json
import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

from foreman.core.executor import Assignment, ExecutionResult
from foreman.core.prompt import build_prompt
from foreman.domain.errors import AuthenticationError, BackendError, BackendUnavailableError
from foreman.domain.task import Task
from foreman.providers.claude_code import BACKEND_ID
from foreman.providers.claude_code.health import MINIMUM_VERSION, installed_version
from foreman.providers.claude_code.stream import (
    ErrorNotice,
    Init,
    Outcome,
    Retry,
    Text,
    ToolUse,
    failure,
    parse_line,
)
from foreman.security.redaction import Redactor
from foreman.security.tool_policy import READ_ONLY_TOOLS, WRITING_TOOLS, ToolPolicy
from foreman.tools.frozen import hook_command
from foreman.tools.process import ProcessRunner, StreamResult

log = logging.getLogger(__name__)

_MESSAGE_EXCERPT = 600
_NO_SUCH_SESSION = "no conversation found"
_HOOK_SECONDS = 60
_SESSION_ID = re.compile(r"^[0-9a-fA-F-]{36}$")


@dataclass
class _Attempt:
    """What one launch of the program produced."""

    init: Init | None = None
    outcome: Outcome | None = None
    category: str | None = None
    process: StreamResult | None = None
    denied: list[ToolUse] = field(default_factory=list)


class ClaudeCodeExecutor:
    backend_id = BACKEND_ID

    def __init__(
        self,
        runner: ProcessRunner,
        redactor: Redactor,
        runs_folder: Path,
        *,
        max_sessions: int = 1,
        max_turns: int = 40,
        model: str | None = None,
        require_subscription: bool = True,
        extra_env: Mapping[str, str] | None = None,
    ) -> None:
        self._runner = runner
        self._redactor = redactor
        self._runs = runs_folder
        self._max_sessions = max_sessions
        self._max_turns = max_turns
        self._model = model
        self._require_subscription = require_subscription
        self._extra_env = {"DISABLE_AUTOUPDATER": "1", **(extra_env or {})}
        self._version_checked = False

    @property
    def label(self) -> str:
        return f"{self.backend_id}:{self._model}" if self._model else self.backend_id

    @property
    def max_sessions(self) -> int:
        return self._max_sessions

    def accepts(self, task: Task) -> bool:
        return True

    async def execute(self, assignment: Assignment) -> ExecutionResult:
        await self._check_version(assignment.workspace)
        folder = self._runs / assignment.run.id
        folder.mkdir(parents=True, exist_ok=True)
        settings = self._write_settings(folder, assignment)

        resume = assignment.previous_session
        if resume and not _SESSION_ID.match(resume):
            resume = None
        attempt = await self._launch(assignment, folder, settings, resume)
        if resume and self._session_is_gone(attempt):
            assignment.report.activity("notice", text="previous session is gone; starting fresh")
            attempt = await self._launch(assignment, folder, settings, None)

        outcome = attempt.outcome
        if outcome and not outcome.is_error and outcome.subtype == "success":
            session = attempt.init.session_id if attempt.init else None
            return ExecutionResult(usage=outcome.usage, session_id=session, summary=outcome.message)
        errors = attempt.process.errors if attempt.process else ""
        raise failure(outcome, attempt.category, errors)

    # Preparation

    async def _check_version(self, cwd: Path) -> None:
        if self._version_checked:
            return
        version = await installed_version(self._runner, cwd)
        if version is None:
            raise BackendUnavailableError(
                "Claude Code is not installed or did not report a version", backend_id=BACKEND_ID
            )
        if version < MINIMUM_VERSION:
            wanted = ".".join(map(str, MINIMUM_VERSION))
            raise BackendUnavailableError(
                f"Claude Code {wanted} or newer is required; run 'claude update'",
                backend_id=BACKEND_ID,
            )
        self._version_checked = True

    def _write_settings(self, folder: Path, assignment: Assignment) -> Path:
        """Write the policy and the hook that enforces it, outside the workspace."""
        task = assignment.task
        policy = ToolPolicy(
            workspace=str(assignment.workspace.resolve()),
            writable=task.writes_files,
            scope=task.file_scope,
            agent_scope=assignment.agent.writable_paths if assignment.agent else (),
        )
        policy_file = folder / "policy.json"
        policy_file.write_text(policy.model_dump_json(), encoding="utf-8")
        program, arguments = hook_command(policy_file)
        hook = {
            "type": "command",
            "command": program,
            "args": arguments,
            "timeout": _HOOK_SECONDS,
            "onFailure": "block",
        }
        settings_file = folder / "settings.json"
        settings = {"hooks": {"PreToolUse": [{"matcher": "*", "hooks": [hook]}]}}
        settings_file.write_text(json.dumps(settings), encoding="utf-8")
        return settings_file

    def _turns(self, assignment: Assignment) -> int:
        limit = assignment.agent.limits.max_turns if assignment.agent else None
        return min(self._max_turns, limit) if limit else self._max_turns

    def _arguments(self, assignment: Assignment, settings: Path) -> list[str]:
        tools = WRITING_TOOLS if assignment.task.writes_files else READ_ONLY_TOOLS
        arguments = [
            "claude",
            "-p",
            "--output-format",
            "stream-json",
            "--verbose",
            "--restricted",
            "--strict-mcp-config",
            "--disable-slash-commands",
            "--permission-mode",
            "dontAsk",
            "--permission-prompts",
            "none",
            "--tools",
            ",".join(tools),
            "--settings",
            str(settings),
            "--max-turns",
            str(self._turns(assignment)),
        ]
        if self._model:
            arguments += ["--model", self._model]
        return arguments

    # Running

    @staticmethod
    def _session_is_gone(attempt: _Attempt) -> bool:
        outcome = attempt.outcome
        return (
            outcome is not None
            and outcome.is_error
            and outcome.turns == 0
            and _NO_SUCH_SESSION in outcome.message.lower()
        )

    async def _launch(
        self, assignment: Assignment, folder: Path, settings: Path, resume: str | None
    ) -> _Attempt:
        arguments = self._arguments(assignment, settings)
        arguments += ["--resume", resume] if resume else ["--session-id", str(uuid4())]
        expected_tools = set(arguments[arguments.index("--tools") + 1].split(","))
        attempt = _Attempt()
        report = assignment.report

        with (folder / "transcript.jsonl").open("a", encoding="utf-8") as transcript:

            def handle(line: str) -> None:
                transcript.write(self._redactor.redact_text(line) + "\n")
                transcript.flush()
                for message in parse_line(line):
                    match message:
                        case Init():
                            self._check_launch(message, expected_tools)
                            attempt.init = message
                            report.session(message.session_id, message.model)
                            report.activity(
                                "session",
                                model=message.model,
                                resumed=resume is not None,
                                tools=", ".join(sorted(message.tools)),
                            )
                        case Text(text=text) if text.strip():
                            report.activity("message", text=text.strip()[:_MESSAGE_EXCERPT])
                        case ToolUse():
                            report.activity(
                                "tool",
                                name=message.name,
                                target=self._relative(message.target, assignment.workspace),
                            )
                        case ErrorNotice(category=category):
                            attempt.category = category
                        case Retry():
                            report.activity(
                                "retry", attempt=message.attempt, error=message.category
                            )
                        case Outcome():
                            attempt.outcome = message
                            self._report_outcome(assignment, message)

            attempt.process = await self._runner.stream(
                tuple(arguments),
                # The long form of the path, matching what the policy compares.
                cwd=assignment.workspace.resolve(),
                stdin=build_prompt(assignment, resumed=resume is not None),
                on_line=handle,
                extra_env=self._extra_env,
            )
        return attempt

    def _check_launch(self, init: Init, expected_tools: set[str]) -> None:
        """Stop at once if the program did not start the way Foreman asked.

        Managed settings or a changed program could otherwise widen what the agent
        can do, or bill something other than your subscription.
        """
        if init.permission_mode != "dontAsk":
            raise BackendError(
                f"Claude Code started in permission mode {init.permission_mode!r}",
                backend_id=BACKEND_ID,
            )
        if extra := set(init.tools) - expected_tools:
            raise BackendError(
                f"Claude Code offered tools that were not requested: {', '.join(sorted(extra))}",
                backend_id=BACKEND_ID,
            )
        if init.mcp_servers:
            raise BackendError("Claude Code connected MCP servers", backend_id=BACKEND_ID)
        if self._require_subscription and (
            init.api_key_source != "none" or init.served_by_anthropic is False
        ):
            raise AuthenticationError(
                "Claude Code is not using your Claude subscription "
                f"(API key source: {init.api_key_source})",
                backend_id=BACKEND_ID,
            )

    def _report_outcome(self, assignment: Assignment, outcome: Outcome) -> None:
        assignment.report.usage(outcome.usage)
        for denied in outcome.denied:
            assignment.report.activity(
                "denied",
                name=denied.name,
                target=self._relative(denied.target, assignment.workspace),
            )
        assignment.report.activity(
            "result",
            ok=not outcome.is_error,
            turns=outcome.turns,
            input_tokens=outcome.usage.input_tokens,
            output_tokens=outcome.usage.output_tokens,
        )

    @staticmethod
    def _relative(target: str, workspace: Path) -> str:
        path = Path(target)
        root = workspace.resolve()
        if path.is_absolute() and path.is_relative_to(root):
            return path.relative_to(root).as_posix()
        return target
