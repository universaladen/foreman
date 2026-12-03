"""Manage providers: what is configured, their keys, and whether they work."""

from dataclasses import dataclass
from enum import StrEnum

from foreman.domain.backend import HealthState, HealthStatus
from foreman.domain.conversation import Conversation, UserMessage
from foreman.domain.errors import (
    AuthenticationError,
    BackendError,
    ConfigError,
    RateLimitError,
)
from foreman.service.engines import Engines


class KeyState(StrEnum):
    SAVED = "saved"
    MISSING = "missing"
    NOT_NEEDED = "not needed"


@dataclass(frozen=True)
class ProviderView:
    name: str
    type: str
    base_url: str | None
    key: KeyState


class ProviderService:
    def __init__(self, engines: Engines) -> None:
        self._engines = engines

    def overview(self) -> list[ProviderView]:
        views = []
        for name, spec in sorted(self._engines.specs.items()):
            if not spec.requires_key:
                key = KeyState.NOT_NEEDED
            elif self._engines.has_key(spec):
                key = KeyState.SAVED
            else:
                key = KeyState.MISSING
            views.append(ProviderView(name, spec.type, spec.base_url, key))
        return views

    def _account(self, name: str) -> str:
        account = self._engines.spec(name).key_account
        if account is None:
            raise ConfigError(f"set base_url under [providers.{name}] first; keys are tied to it")
        return account

    def set_key(self, name: str, value: str) -> str:
        """Save a key and return the server it is tied to."""
        account = self._account(name)
        self._engines.secrets.set(account, value)
        return account.partition("@")[2]

    def delete_key(self, name: str) -> bool:
        return self._engines.secrets.delete(self._account(name))

    async def models(self, name: str) -> list[str]:
        return await self._engines.provider(name).list_models()

    async def check(self, name: str, model: str | None = None) -> HealthStatus:
        """List models to prove access; with ``model``, also send a tiny request."""

        def status(state: HealthState, detail: str) -> HealthStatus:
            return HealthStatus(backend_id=name, state=state, detail=detail)

        spec = self._engines.spec(name)
        if spec.requires_key and not self._engines.has_key(spec):
            return status(
                HealthState.UNAUTHENTICATED,
                f"no API key saved; run: foreman provider set-key {name}",
            )
        try:
            provider = self._engines.provider(name)
            found = await provider.list_models()
            if model is None:
                return status(
                    HealthState.HEALTHY,
                    f"reachable, {len(found)} models (no request sent to a model)",
                )
            hello = Conversation(
                system="Answer briefly.", messages=(UserMessage(text="Reply with the word OK."),)
            )
            await provider.complete(model, hello, ())
        except AuthenticationError as error:
            return status(HealthState.UNAUTHENTICATED, str(error))
        except RateLimitError as error:
            return status(HealthState.RATE_LIMITED, str(error))
        except (BackendError, ConfigError) as error:
            return status(HealthState.UNREACHABLE, str(error))
        return status(HealthState.HEALTHY, f"{model} answered a test request")
