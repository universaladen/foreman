"""Long-lived project knowledge."""

from enum import StrEnum
from typing import Self

from pydantic import AwareDatetime, Field, model_validator

from foreman.domain.base import (
    DomainModel,
    MemoryId,
    NonEmptyStr,
    ProjectId,
    RunId,
    new_id,
    utc_now,
)


class MemoryKind(StrEnum):
    OBJECTIVE = "objective"
    ARCHITECTURE = "architecture"
    DECISION = "decision"
    BUG = "bug"
    HISTORY = "history"
    LESSON = "lesson"
    CONVERSATION_SUMMARY = "conversation_summary"


class MemoryOrigin(StrEnum):
    USER = "user"
    AGENT = "agent"
    SYSTEM = "system"
    """Recorded by Foreman from observed facts."""


class TrustLevel(StrEnum):
    PROPOSED = "proposed"
    VERIFIED = "verified"
    """Backed by evidence Foreman observed."""
    APPROVED = "approved"
    """Confirmed by the user."""


ENTRY_BODY_LIMIT = 4000
ENTRY_TITLE_LIMIT = 200


class MemoryEntry(DomainModel):
    id: MemoryId = Field(default_factory=lambda: MemoryId(new_id("mem")))
    project_id: ProjectId
    kind: MemoryKind
    title: NonEmptyStr = Field(max_length=ENTRY_TITLE_LIMIT)
    body: NonEmptyStr = Field(max_length=ENTRY_BODY_LIMIT)
    origin: MemoryOrigin
    source_run_id: RunId | None = None
    trust: TrustLevel = TrustLevel.PROPOSED
    tags: frozenset[str] = frozenset()
    created_at: AwareDatetime = Field(default_factory=utc_now)

    @model_validator(mode="after")
    def _agent_claims_are_traceable(self) -> Self:
        if self.origin is MemoryOrigin.AGENT and self.source_run_id is None:
            raise ValueError("memory written by an agent must name the run it came from")
        return self


class MemoryHit(DomainModel):
    """An entry found for a question, with how well it matched."""

    entry: MemoryEntry
    score: float
