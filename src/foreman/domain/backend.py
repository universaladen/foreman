"""Descriptions of AI backends: agent engines and model providers."""

from enum import StrEnum

from pydantic import AwareDatetime, Field

from foreman.domain.base import DomainModel, NonEmptyStr, PositiveInt, Slug, utc_now


class BackendKind(StrEnum):
    AGENT_ENGINE = "agent_engine"
    """Runs its own tool loop, for example Claude Code."""
    MODEL_PROVIDER = "model_provider"
    """Returns model output; Foreman runs the tool loop."""


class Capability(StrEnum):
    TOOL_USE = "tool_use"
    STRUCTURED_OUTPUT = "structured_output"
    STREAMING = "streaming"
    SESSION_RESUME = "session_resume"
    VISION = "vision"
    USAGE_REPORTING = "usage_reporting"


class ModelDescriptor(DomainModel):
    model: NonEmptyStr
    context_window: PositiveInt | None = None
    """``None`` means unknown; never substitute a guess."""
    capabilities: frozenset[Capability] = frozenset()
    sends_data_offsite: bool
    """True when prompts leave this computer, including via a local proxy."""


class BackendDescriptor(DomainModel):
    id: Slug
    display_name: NonEmptyStr
    kind: BackendKind
    capabilities: frozenset[Capability] = frozenset()


class HealthState(StrEnum):
    HEALTHY = "healthy"
    UNAUTHENTICATED = "unauthenticated"
    UNREACHABLE = "unreachable"
    RATE_LIMITED = "rate_limited"
    NOT_INSTALLED = "not_installed"


class HealthStatus(DomainModel):
    backend_id: Slug
    state: HealthState
    detail: str = ""
    checked_at: AwareDatetime = Field(default_factory=utc_now)
