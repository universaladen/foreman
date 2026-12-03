"""Carry out a task with a model, running the tool loop in Foreman.

The model can only ask. Every request is checked against the task's policy and
performed here, so a provider never touches the project directly.
"""

import asyncio
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from foreman.core.executor import Assignment, ExecutionResult
from foreman.core.prompt import build_prompt
from foreman.domain.backend import Capability, ModelDescriptor
from foreman.domain.conversation import (
    Conversation,
    ModelTurn,
    StopReason,
    ToolMessage,
    ToolSpec,
    UserMessage,
)
from foreman.domain.errors import (
    BackendError,
    BackendUnavailableError,
    ContextTooLargeError,
    RefusalError,
)
from foreman.domain.provider import ModelProvider
from foreman.domain.run import Usage
from foreman.domain.task import Task
from foreman.runtime.history import History
from foreman.runtime.tools import offered, perform
from foreman.security.redaction import Redactor
from foreman.security.tool_policy import ToolPolicy
from foreman.tools.files import FileTools

_SYSTEM = (
    "You are a careful software engineer. You act only through the tools provided: "
    "file paths are relative to the project folder. Read a file before editing it. "
    "Use one tool at a time and check its result. When the work is complete, reply "
    "with a short summary and do not call any more tools."
)
_MESSAGE_EXCERPT = 600
_CHARACTERS_PER_TOKEN = 3.5
_REPLY_SHARE = 0.25
_KEPT_RESULTS = 2
_REMOVED = "[earlier output removed to save space; run the tool again if you need it]"


class Price:
    def __init__(self, input_per_million: Decimal, output_per_million: Decimal) -> None:
        self.input_per_million = input_per_million
        self.output_per_million = output_per_million

    def of(self, usage: Usage) -> Decimal | None:
        if usage.input_tokens is None or usage.output_tokens is None:
            return None
        return (
            usage.input_tokens * self.input_per_million
            + usage.output_tokens * self.output_per_million
        ) / 1_000_000


def _add(first: int | None, second: int | None) -> int | None:
    if first is None:
        return second
    return first if second is None else first + second


def _size(conversation: Conversation, tools: tuple[ToolSpec, ...]) -> int:
    """A deliberately generous estimate of the tokens a request needs."""
    characters = len(conversation.model_dump_json(exclude={"messages": {"__all__": {"native"}}}))
    characters += sum(len(tool.model_dump_json()) for tool in tools)
    return int(characters / _CHARACTERS_PER_TOKEN)


def fit(conversation: Conversation, tools: tuple[ToolSpec, ...], window: int) -> Conversation:
    """Shrink old tool output until the request fits, or say that it cannot."""
    budget = int(window * (1 - _REPLY_SHARE))
    messages = list(conversation.messages)
    results = [i for i, message in enumerate(messages) if isinstance(message, ToolMessage)]
    current = conversation
    for index in results[:-_KEPT_RESULTS] if len(results) > _KEPT_RESULTS else []:
        if _size(current, tools) <= budget:
            break
        message = messages[index]
        assert isinstance(message, ToolMessage)  # noqa: S101 - selected above
        messages[index] = message.evolve(
            results=tuple(r.evolve(content=_REMOVED) for r in message.results)
        )
        current = conversation.evolve(messages=tuple(messages))
    if _size(current, tools) > budget:
        raise ContextTooLargeError(
            f"the task needs more than the model's {window} token window", backend_id="runtime"
        )
    return current


class ModelAgentExecutor:
    def __init__(
        self,
        provider: ModelProvider,
        model: str,
        sessions: Path,
        redactor: Redactor,
        *,
        max_turns: int = 30,
        max_sessions: int = 1,
        price: Price | None = None,
    ) -> None:
        self._provider = provider
        self.model = model
        self._history = History(sessions, redactor)
        self._max_turns = max_turns
        self._max_sessions = max_sessions
        self._price = price

    @property
    def backend_id(self) -> str:
        return self._provider.backend_id

    @property
    def label(self) -> str:
        return f"{self.backend_id}:{self.model}"

    @property
    def max_sessions(self) -> int:
        return self._max_sessions

    def accepts(self, task: Task) -> bool:
        return True

    def _start(self, assignment: Assignment) -> tuple[str, Conversation, bool]:
        if previous := assignment.previous_session:
            saved = self._history.load(previous, self.backend_id, self.model)
            if saved is not None:
                prompt = build_prompt(assignment, resumed=True)
                return previous, saved.adding(UserMessage(text=prompt)), True
        prompt = build_prompt(assignment, resumed=False)
        fresh = Conversation(system=_SYSTEM, messages=(UserMessage(text=prompt),))
        return uuid4().hex, fresh, False

    async def execute(self, assignment: Assignment) -> ExecutionResult:
        descriptor = await self._provider.describe(self.model)
        self._require_tools(descriptor)
        session_id, conversation, resumed = self._start(assignment)
        tools = offered(assignment.task.writes_files)
        report = assignment.report
        report.session(session_id, self.model)
        report.activity(
            "session",
            model=self.label,
            resumed=resumed,
            tools=", ".join(sorted(tool.name for tool in tools)),
        )
        policy = ToolPolicy(
            workspace=str(assignment.workspace.resolve()),
            writable=assignment.task.writes_files,
            scope=assignment.task.file_scope,
            agent_scope=assignment.agent.writable_paths if assignment.agent else (),
        )
        limit = assignment.agent.limits.max_turns if assignment.agent else None
        max_turns = min(self._max_turns, limit) if limit else self._max_turns
        files = FileTools(assignment.workspace)
        usage = Usage()
        last_words = ""

        for turn in range(1, max_turns + 1):
            if descriptor.context_window:
                conversation = fit(conversation, tools, descriptor.context_window)
            reply = await self._provider.complete(self.model, conversation, tools)
            usage = self._total(usage, reply)
            report.usage(usage)
            message = reply.message
            if message.text.strip():
                last_words = message.text.strip()
                report.activity("message", text=last_words[:_MESSAGE_EXCERPT])
            if reply.stop is StopReason.REFUSAL:
                raise RefusalError("the model declined the task", backend_id=self.backend_id)

            if message.tool_calls:
                results = []
                for call in message.tool_calls:
                    # File work happens off the event loop so other tasks keep moving.
                    done = await asyncio.to_thread(perform, call, policy, files)
                    kind = "denied" if done.refused else "tool"
                    report.activity(kind, name=call.name, target=done.target)
                    results.append(done.result)
                # Saved only as a complete exchange: a call without its result
                # cannot be sent back to a provider.
                conversation = conversation.adding(message, ToolMessage(results=tuple(results)))
                self._history.save(session_id, self.backend_id, self.model, conversation)
                continue

            if reply.stop is StopReason.LENGTH:
                raise BackendError("the reply was cut off", backend_id=self.backend_id)
            if message.text.strip():
                conversation = conversation.adding(message)
                self._history.save(session_id, self.backend_id, self.model, conversation)
            report.activity(
                "result",
                ok=True,
                turns=turn,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
            )
            return ExecutionResult(
                usage=usage, session_id=session_id, summary=message.text.strip() or last_words
            )

        raise BackendError(
            f"reached the limit of {max_turns} turns before finishing",
            backend_id=self.backend_id,
        )

    def _require_tools(self, descriptor: ModelDescriptor) -> None:
        if Capability.TOOL_USE not in descriptor.capabilities:
            raise BackendUnavailableError(
                f"the model {descriptor.model} cannot use tools", backend_id=self.backend_id
            )

    def _total(self, usage: Usage, reply: ModelTurn) -> Usage:
        combined = Usage(
            input_tokens=_add(usage.input_tokens, reply.usage.input_tokens),
            output_tokens=_add(usage.output_tokens, reply.usage.output_tokens),
        )
        if self._price is None:
            return combined
        return combined.evolve(estimated_cost_usd=self._price.of(combined))
