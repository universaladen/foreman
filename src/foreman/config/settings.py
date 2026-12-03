"""User settings, read from ``config.toml``.

Settings never hold secrets. Unknown keys are rejected, so a mistyped option
cannot be silently ignored.
"""

import tomllib
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import Annotated

from pydantic import Field, StringConstraints, ValidationError, field_validator

from foreman.domain.base import DomainModel, NonEmptyStr, PositiveInt, Slug
from foreman.domain.errors import ConfigError
from foreman.domain.safety import AutonomyLevel

# A backend, optionally followed by ':' and a model name (which may contain ':').
Preference = Annotated[
    str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]{0,63}(:[A-Za-z0-9][A-Za-z0-9._:/@\[\]-]*)?$")
]


class LogLevel(StrEnum):
    DEBUG = "DEBUG"
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"


class LimitSettings(DomainModel):
    max_parallel_runs: PositiveInt = Field(default=2, le=16)
    max_claude_sessions: PositiveInt = Field(default=1, le=8)
    task_max_attempts: PositiveInt = Field(default=3, le=10)
    run_timeout_minutes: PositiveInt = Field(default=30, le=24 * 60)


class LoggingSettings(DomainModel):
    level: LogLevel = LogLevel.INFO
    max_file_mb: PositiveInt = Field(default=10, le=1024)
    backup_count: PositiveInt = Field(default=5, le=100)
    console: bool = True


class ClaudeSettings(DomainModel):
    model: str | None = Field(default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9._\[\]-]{0,99}$")
    """A model name or alias such as ``sonnet``; unset uses Claude Code's default."""
    max_turns: PositiveInt = Field(default=40, le=500)


class ModelAgentSettings(DomainModel):
    """Limits for models that Foreman drives itself."""

    max_turns: PositiveInt = Field(default=30, le=500)


class ProviderSettings(DomainModel):
    """Overrides for a built-in provider, or the definition of a new one."""

    type: Slug | None = None
    """The adapter, for example ``openai-compatible``. Required for new providers."""
    base_url: NonEmptyStr | None = None
    requires_key: bool | None = None
    context_tokens: PositiveInt | None = Field(default=None, le=4_000_000)
    """The context window to assume or, for Ollama, to request."""
    max_output_tokens: PositiveInt | None = Field(default=None, le=1_000_000)
    timeout_seconds: PositiveInt = Field(default=600, le=24 * 3600)
    max_sessions: PositiveInt | None = Field(default=None, le=16)
    think: bool = False
    """Ask Ollama models to reason before answering: slower, sometimes better."""
    workspace_id: NonEmptyStr | None = None


class MemorySettings(DomainModel):
    enabled: bool = True
    """Record accepted work and recall relevant notes for new tasks."""
    budget_chars: int = Field(default=4000, ge=500, le=40_000)
    """Most characters of notes added to one task's instructions."""
    max_entries: PositiveInt = Field(default=8, le=30)


class SafetySettings(DomainModel):
    allow_elevated: bool = False
    """Let engines and checks run while Foreman has administrator rights. They get them too."""


class RoutingSettings(DomainModel):
    """Which backends do the work, in order of preference: ``backend`` or ``backend:model``."""

    default: tuple[Preference, ...] = Field(default=("claude-code",), min_length=1)
    agents: dict[Slug, Annotated[tuple[Preference, ...], Field(min_length=1)]] = Field(
        default_factory=dict
    )


class PriceSettings(DomainModel):
    """Your provider's prices in US dollars, used only to estimate cost."""

    input_per_million: Decimal = Field(ge=0)
    output_per_million: Decimal = Field(ge=0)


class Settings(DomainModel):
    autonomy: AutonomyLevel = AutonomyLevel.SEMI_AUTONOMOUS
    limits: LimitSettings = LimitSettings()
    logging: LoggingSettings = LoggingSettings()
    claude: ClaudeSettings = ClaudeSettings()
    model_agent: ModelAgentSettings = ModelAgentSettings()
    providers: dict[Slug, ProviderSettings] = Field(default_factory=dict)
    routing: RoutingSettings = RoutingSettings()
    memory: MemorySettings = MemorySettings()
    safety: SafetySettings = SafetySettings()
    prices: dict[Preference, PriceSettings] = Field(default_factory=dict)

    @field_validator("autonomy")
    @classmethod
    def _autonomous_needs_a_sandbox(cls, value: AutonomyLevel) -> AutonomyLevel:
        if value is AutonomyLevel.AUTONOMOUS:
            raise ValueError(
                "autonomous mode is unavailable until the container sandbox is implemented"
            )
        return value


def load_settings(path: Path) -> Settings:
    """Load settings from ``path``; a missing file means all defaults."""
    try:
        # utf-8-sig accepts the byte order mark that some Windows editors add.
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return Settings()
    except UnicodeDecodeError as error:
        raise ConfigError(f"{path} is not valid UTF-8") from error
    except OSError as error:
        raise ConfigError(f"cannot read {path}: {error.strerror}") from error

    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"{path} is not valid TOML: {error}") from error

    try:
        return Settings.model_validate(data)
    except ValidationError as error:
        # Leave input values out: someone may have pasted a credential here.
        problems = "; ".join(
            f"{'.'.join(str(part) for part in item['loc'])}: {item['msg']}"
            for item in error.errors(include_input=False, include_url=False)
        )
        raise ConfigError(f"invalid settings in {path}: {problems}") from None


def save_settings(path: Path, settings: Settings) -> None:
    """Write ``settings`` to ``path``, keeping the previous file as ``<name>.bak``.

    Only values that differ from the defaults are written. Comments in an earlier
    file are not kept, which is why the old file is saved alongside.
    """
    from foreman.config.tomlw import dumps

    text = dumps(settings.model_dump(mode="python", exclude_defaults=True))
    try:
        if path.exists():
            path.with_name(path.name + ".bak").write_bytes(path.read_bytes())
        path.write_text(text, encoding="utf-8")
    except OSError as error:
        raise ConfigError(f"cannot write {path}: {error.strerror}") from error
