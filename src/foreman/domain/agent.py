"""Declarative agent definitions."""

from typing import Self

from pydantic import model_validator

from foreman.domain.base import USER_ACTOR, DomainModel, NonEmptyStr, PositiveInt, Slug
from foreman.domain.safety import ActionKind
from foreman.domain.task import ScopePath

SUPPORTED_ACTIONS = frozenset({ActionKind.READ, ActionKind.WRITE})
"""What an agent can be allowed to do today. Running commands, network use and the rest
need the approval system (Phase 9)."""


class ModelPreference(DomainModel):
    backend_id: Slug
    model: NonEmptyStr | None = None
    """``None`` selects the backend's default model."""

    def __str__(self) -> str:
        return f"{self.backend_id}:{self.model}" if self.model else self.backend_id


class AgentLimits(DomainModel):
    """Caps on one attempt. Unset means the global setting applies; these only tighten it."""

    max_turns: PositiveInt | None = None
    timeout_seconds: PositiveInt | None = None


class AgentDefinition(DomainModel):
    name: Slug
    display_name: NonEmptyStr
    description: str = ""
    """One line saying what the agent is for."""
    instructions: NonEmptyStr
    extra_instructions: str = ""
    """Your additions, kept apart so the built-in text can be left as it is."""
    allowed_actions: frozenset[ActionKind] = frozenset({ActionKind.READ})
    """Upper bound on what the agent may attempt. Policy can only narrow it."""
    writable_paths: tuple[ScopePath, ...] = ()
    """Where the agent may change files, in addition to each task's own scope.
    Empty means anywhere the task's scope allows."""
    model_preferences: tuple[ModelPreference, ...] = ()
    """Tried in order. Empty means the default routing applies."""
    limits: AgentLimits = AgentLimits()
    enabled: bool = True

    @property
    def can_write(self) -> bool:
        return ActionKind.WRITE in self.allowed_actions

    @model_validator(mode="after")
    def _is_consistent(self) -> Self:
        if self.name == USER_ACTOR:
            raise ValueError("the name 'user' is reserved for the person in control")
        if ActionKind.READ not in self.allowed_actions:
            raise ValueError("an agent must be allowed to read")
        if self.writable_paths and not self.can_write:
            raise ValueError("writable_paths needs the 'write' action")
        if len(set(self.model_preferences)) != len(self.model_preferences):
            raise ValueError("duplicate model preference")
        return self
