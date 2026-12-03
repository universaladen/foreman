"""Autonomy levels, action kinds and approval requests.

These are the vocabulary of the policy layer. Enforcement arrives with the
permission system; nothing in this module grants or blocks anything by itself.
"""

from enum import StrEnum
from typing import Self

from pydantic import AwareDatetime, Field, model_validator

from foreman.domain.base import (
    ApprovalId,
    DomainModel,
    NonEmptyStr,
    ProjectId,
    RunId,
    TaskId,
    new_id,
    utc_now,
)


class AutonomyLevel(StrEnum):
    SUPERVISED = "supervised"
    SEMI_AUTONOMOUS = "semi-autonomous"
    AUTONOMOUS = "autonomous"


class ActionKind(StrEnum):
    READ = "read"
    WRITE = "write"
    DELETE = "delete"
    COMMAND = "command"
    NETWORK = "network"
    DEPENDENCY_INSTALL = "dependency_install"
    MERGE = "merge"


class ApprovalStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    DENIED = "denied"
    REVOKED = "revoked"
    """Approved once, then withdrawn by the user."""


class Approval(DomainModel):
    """A question put to the user before an action is allowed."""

    id: ApprovalId = Field(default_factory=lambda: ApprovalId(new_id("appr")))
    project_id: ProjectId
    task_id: TaskId | None = None
    run_id: RunId | None = None
    action: ActionKind
    summary: NonEmptyStr
    command: tuple[str, ...] = ()
    """The exact program and arguments, when the question is about running a command."""
    status: ApprovalStatus = ApprovalStatus.PENDING
    requested_at: AwareDatetime = Field(default_factory=utc_now)
    decided_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def _decision_is_consistent(self) -> Self:
        pending = self.status is ApprovalStatus.PENDING
        if pending and self.decided_at is not None:
            raise ValueError("a pending approval cannot have a decision time")
        if not pending and self.decided_at is None:
            raise ValueError("a decided approval needs a decision time")
        return self
