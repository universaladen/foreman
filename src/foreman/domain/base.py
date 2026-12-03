"""Shared building blocks for domain models."""

from datetime import UTC, datetime
from typing import Annotated, Any, NewType, Self
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

ProjectId = NewType("ProjectId", str)
ObjectiveId = NewType("ObjectiveId", str)
MilestoneId = NewType("MilestoneId", str)
TaskId = NewType("TaskId", str)
CheckId = NewType("CheckId", str)
RunId = NewType("RunId", str)
ApprovalId = NewType("ApprovalId", str)
MemoryId = NewType("MemoryId", str)
EventId = NewType("EventId", str)

NonEmptyStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]

# Names used for agents and backends: stable, file-system and URL safe.
Slug = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]{0,63}$")]

NonNegativeInt = Annotated[int, Field(ge=0)]
PositiveInt = Annotated[int, Field(gt=0)]

USER_ACTOR = "user"
"""The person in control. No agent may use this name."""
MANUAL_BACKEND = "manual"
"""Backend id of work the user performs by hand."""


def new_id(prefix: str) -> str:
    """Return a random identifier such as ``task_3f9a...``."""
    return f"{prefix}_{uuid4().hex}"


def utc_now() -> datetime:
    return datetime.now(UTC)


class DomainModel(BaseModel):
    """Immutable, strictly-shaped record.

    Unknown fields are rejected so that malformed model output fails loudly.
    Change a record with :meth:`evolve`; Pydantic's ``model_copy(update=...)``
    skips validation and must not be used for changes.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    def evolve(self, **changes: Any) -> Self:
        """Return a validated copy with ``changes`` applied."""
        current = {name: getattr(self, name) for name in type(self).model_fields}
        return type(self).model_validate({**current, **changes})
