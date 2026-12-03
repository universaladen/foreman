"""Tasks, their acceptance checks and their file scope.

Allowed state *transitions* are defined by the orchestration core. This module
only guarantees that each individual task record is well formed.
"""

from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, AwareDatetime, Field, model_validator

from foreman.domain.base import (
    CheckId,
    DomainModel,
    MilestoneId,
    NonEmptyStr,
    NonNegativeInt,
    ObjectiveId,
    PositiveInt,
    ProjectId,
    Slug,
    TaskId,
    new_id,
    utc_now,
)


class TaskStatus(StrEnum):
    PENDING = "pending"
    READY = "ready"
    RUNNING = "running"
    VERIFYING = "verifying"
    REVIEWING = "reviewing"
    REWORK = "rework"
    AWAITING_APPROVAL = "awaiting_approval"
    BLOCKED = "blocked"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"

    @property
    def is_terminal(self) -> bool:
        return self in (TaskStatus.DONE, TaskStatus.FAILED, TaskStatus.CANCELLED)


def _normalise_scope_path(value: str) -> str:
    """Validate a project-relative path or glob and return it with ``/`` separators.

    Windows quirks are rejected rather than repaired: trailing dots and spaces
    are silently stripped by the file system (so ``.git.`` opens ``.git``), and a
    colon selects a drive or an alternate data stream.
    """
    path = value.replace("\\", "/")
    if not path:
        raise ValueError("scope path must not be empty")
    if path.startswith("/"):
        raise ValueError(f"scope path must be relative to the project: {value!r}")
    if ":" in path:
        raise ValueError(f"scope path must not contain ':': {value!r}")
    if any(ord(char) < 32 for char in path):
        raise ValueError("scope path must not contain control characters")
    parts = path.removesuffix("/").split("/")
    for part in parts:
        if part in ("", ".", ".."):
            raise ValueError(f"scope path has an empty, '.' or '..' segment: {value!r}")
        if part != part.rstrip(". "):
            raise ValueError(f"scope path segment ends with a dot or space: {value!r}")
        if part.lower() in (".git", "git~1"):
            raise ValueError(f"scope path must not reach into git internals: {value!r}")
    return path


ScopePath = Annotated[str, AfterValidator(_normalise_scope_path)]


class _Check(DomainModel):
    id: CheckId = Field(default_factory=lambda: CheckId(new_id("check")))
    description: NonEmptyStr


class CommandCheck(_Check):
    """A command Foreman runs itself; the exit code decides the result."""

    kind: Literal["command"] = "command"
    argv: tuple[str, ...] = Field(min_length=1)
    """Program and arguments, passed without a shell."""
    expected_exit_code: int = 0
    timeout_seconds: PositiveInt = 600

    @model_validator(mode="after")
    def _program_is_named(self) -> Self:
        if not self.argv[0].strip():
            raise ValueError("the first argv element must name a program")
        return self


class ManualCheck(_Check):
    """A criterion only the user can confirm."""

    kind: Literal["manual"] = "manual"


class SummaryCheck(_Check):
    """Foreman checks that the agent's final summary mentions each phrase.

    Useful for analysis tasks that change no files. It shows the finding was
    reported, not that it is correct, so pair it with your own review.
    """

    kind: Literal["summary"] = "summary"
    mentions: tuple[NonEmptyStr, ...] = ()
    plan: bool = False
    """The summary must contain a plan Foreman accepts (used when drafting plans)."""

    @model_validator(mode="after")
    def _asks_for_something(self) -> Self:
        if not self.mentions and not self.plan:
            raise ValueError("a summary check needs 'mentions' or 'plan'")
        return self

    @property
    def expected_exit_code(self) -> int:
        """Results are recorded like commands: zero means every phrase was found."""
        return 0


AcceptanceCheck = Annotated[CommandCheck | ManualCheck | SummaryCheck, Field(discriminator="kind")]

AutomaticCheck = CommandCheck | SummaryCheck
"""Checks Foreman evaluates without the user."""


class Task(DomainModel):
    id: TaskId = Field(default_factory=lambda: TaskId(new_id("task")))
    project_id: ProjectId
    objective_id: ObjectiveId
    milestone_id: MilestoneId | None = None
    title: NonEmptyStr
    description: NonEmptyStr
    agent: Slug
    status: TaskStatus = TaskStatus.PENDING
    status_detail: str = ""
    """Why the task is in this state, when that needs explaining."""
    depends_on: tuple[TaskId, ...] = ()
    writes_files: bool
    file_scope: tuple[ScopePath, ...] = ()
    """Paths or globs the task may change."""
    acceptance_checks: tuple[AcceptanceCheck, ...] = Field(min_length=1)
    """Defined before execution; a task without a way to verify it is rejected."""
    max_attempts: PositiveInt = 3
    attempts: NonNegativeInt = 0
    created_at: AwareDatetime = Field(default_factory=utc_now)

    @model_validator(mode="after")
    def _is_consistent(self) -> Self:
        if self.id in self.depends_on:
            raise ValueError("a task cannot depend on itself")
        if len(set(self.depends_on)) != len(self.depends_on):
            raise ValueError("duplicate dependency")
        check_ids = [check.id for check in self.acceptance_checks]
        if len(set(check_ids)) != len(check_ids):
            raise ValueError("duplicate acceptance check id")
        if self.writes_files and not self.file_scope:
            raise ValueError("a task that writes files must declare its file scope")
        if not self.writes_files and self.file_scope:
            raise ValueError("a read-only task cannot declare a file scope")
        if self.attempts > self.max_attempts:
            raise ValueError("attempts exceed max_attempts")
        return self
