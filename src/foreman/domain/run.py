"""One attempt at executing a task."""

from decimal import Decimal
from enum import StrEnum
from typing import Self

from pydantic import AwareDatetime, Field, model_validator

from foreman.domain.base import (
    DomainModel,
    NonEmptyStr,
    NonNegativeInt,
    PositiveInt,
    RunId,
    Slug,
    TaskId,
    new_id,
    utc_now,
)
from foreman.domain.errors import FailureCategory

SUMMARY_LIMIT = 20_000


class RunStatus(StrEnum):
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    """The backend finished. This does not mean the task is done."""
    FAILED = "failed"
    CANCELLED = "cancelled"


class Usage(DomainModel):
    """Consumption reported by a backend. ``None`` means it was not reported."""

    input_tokens: NonNegativeInt | None = None
    output_tokens: NonNegativeInt | None = None
    estimated_cost_usd: Decimal | None = Field(default=None, ge=0)


class FailureInfo(DomainModel):
    category: FailureCategory
    message: NonEmptyStr


class TaskRun(DomainModel):
    id: RunId = Field(default_factory=lambda: RunId(new_id("run")))
    task_id: TaskId
    attempt: PositiveInt
    agent: Slug
    backend_id: Slug
    model: NonEmptyStr | None = None
    selection_reason: NonEmptyStr
    """Why the router picked this backend and model."""
    session_id: NonEmptyStr | None = None
    """Backend session identifier, used to resume."""
    status: RunStatus = RunStatus.RUNNING
    started_at: AwareDatetime = Field(default_factory=utc_now)
    finished_at: AwareDatetime | None = None
    usage: Usage = Usage()
    failure: FailureInfo | None = None
    summary: str = Field(default="", max_length=SUMMARY_LIMIT)
    """What the agent said it did or found, as its final message."""

    @model_validator(mode="after")
    def _is_consistent(self) -> Self:
        running = self.status is RunStatus.RUNNING
        if running and self.finished_at is not None:
            raise ValueError("a running run cannot have a finish time")
        if not running and self.finished_at is None:
            raise ValueError("a finished run needs a finish time")
        if self.finished_at is not None and self.finished_at < self.started_at:
            raise ValueError("a run cannot finish before it starts")
        if (self.status is RunStatus.FAILED) != (self.failure is not None):
            raise ValueError("failure details are required for, and only for, failed runs")
        return self
