"""The contract for anything that can carry out a task automatically."""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from pydantic import JsonValue

from foreman.domain.agent import AgentDefinition
from foreman.domain.run import TaskRun, Usage
from foreman.domain.task import Task


class Reporter(Protocol):
    """How an executor tells Foreman what is happening while it works."""

    def session(self, session_id: str, model: str | None) -> None:
        """Record the backend session as soon as it exists, so it can be resumed."""
        ...

    def usage(self, usage: Usage) -> None: ...

    def activity(self, kind: str, **details: JsonValue) -> None:
        """Log an event named ``engine.<kind>``."""
        ...


class SilentReporter:
    def session(self, session_id: str, model: str | None) -> None:
        pass

    def usage(self, usage: Usage) -> None:
        pass

    def activity(self, kind: str, **details: JsonValue) -> None:
        pass


@dataclass(frozen=True)
class Assignment:
    task: Task
    run: TaskRun
    workspace: Path
    """The only folder the executor should work in."""
    objective: str = ""
    feedback: tuple[str, ...] = ()
    """Why the previous attempt was not accepted."""
    previous_session: str | None = None
    """A session of this backend that worked on the same task."""
    report: Reporter = field(default_factory=SilentReporter)
    agent: AgentDefinition | None = None
    """The agent the task is for: its instructions and limits."""
    context: tuple[tuple[str, str], ...] = ()
    """What tasks this one depends on reported, as (title, summary)."""
    memory: tuple[tuple[str, str], ...] = ()
    """Notes from earlier work on the project that matched this task, as (heading, text)."""


@dataclass(frozen=True)
class ExecutionResult:
    usage: Usage = field(default_factory=Usage)
    session_id: str | None = None
    summary: str = ""
    """The agent's closing message."""


class Executor(Protocol):
    @property
    def backend_id(self) -> str: ...

    @property
    def label(self) -> str:
        """Backend and model, as shown to the user: ``ollama:llama3.2``."""
        ...

    @property
    def max_sessions(self) -> int:
        """How many attempts may use this backend at once, across all processes."""
        ...

    def accepts(self, task: Task) -> bool: ...

    async def execute(self, assignment: Assignment) -> ExecutionResult:
        """Do the work. Raise :class:`~foreman.domain.errors.BackendError` on failure.

        Returning means the work was attempted, never that it is correct. Must stop
        cleanly when cancelled.
        """
        ...
