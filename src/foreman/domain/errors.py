"""Error types shared by every layer.

Backends translate their own failures into these so that retry and fallback
decisions never depend on a particular provider.
"""

from enum import StrEnum


class FailureCategory(StrEnum):
    AUTHENTICATION = "authentication"
    RATE_LIMITED = "rate_limited"
    UNAVAILABLE = "unavailable"
    CONTEXT_TOO_LARGE = "context_too_large"
    REFUSED = "refused"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"
    VERIFICATION = "verification"
    INTERRUPTED = "interrupted"
    INTERNAL = "internal"


class ForemanError(Exception):
    """Base class for errors Foreman raises deliberately."""


class ConfigError(ForemanError):
    """The configuration or runtime environment is invalid."""


class NotFoundError(ForemanError):
    """A record that was asked for does not exist."""


class ConflictError(ForemanError):
    """The request clashes with the current state."""


class TransitionError(ConflictError):
    """A task cannot move to the requested state."""


class PlanError(ForemanError):
    """A plan is malformed or contradicts itself."""


class WorkspaceError(ForemanError):
    """A git repository or worktree operation failed."""


class BackendError(ForemanError):
    """An agent engine or model provider failed."""

    category: FailureCategory = FailureCategory.INTERNAL
    retryable: bool = False
    """Whether the same backend may succeed if tried again later."""

    def __init__(self, message: str, *, backend_id: str) -> None:
        super().__init__(message)
        self.backend_id = backend_id


class AuthenticationError(BackendError):
    category = FailureCategory.AUTHENTICATION


class RateLimitError(BackendError):
    category = FailureCategory.RATE_LIMITED
    retryable = True

    def __init__(
        self, message: str, *, backend_id: str, retry_after_seconds: float | None = None
    ) -> None:
        super().__init__(message, backend_id=backend_id)
        self.retry_after_seconds = retry_after_seconds


class BackendUnavailableError(BackendError):
    category = FailureCategory.UNAVAILABLE
    retryable = True


class ContextTooLargeError(BackendError):
    category = FailureCategory.CONTEXT_TOO_LARGE


class RefusalError(BackendError):
    category = FailureCategory.REFUSED


class BackendTimeoutError(BackendError):
    category = FailureCategory.TIMEOUT
    retryable = True
