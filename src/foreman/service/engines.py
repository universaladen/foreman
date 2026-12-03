"""Build the engines named in your routing preferences."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace

from foreman.config.paths import AppPaths
from foreman.config.settings import Settings
from foreman.core.agents import AgentRegistry
from foreman.core.executor import Executor
from foreman.core.routing import ListRouter, PreferenceRouter, Router
from foreman.domain.errors import ForemanError, NotFoundError
from foreman.domain.provider import ModelProvider
from foreman.providers.catalog import BuildContext, ProviderSpec, build_provider, provider_specs
from foreman.providers.claude_code import BACKEND_ID as CLAUDE_CODE
from foreman.providers.claude_code.executor import ClaudeCodeExecutor
from foreman.runtime.executor import ModelAgentExecutor, Price
from foreman.security.credentials import SecretStore
from foreman.security.redaction import Redactor
from foreman.service.agents import preferences_for
from foreman.tools.process import ProcessRunner


@dataclass(frozen=True)
class EngineContext:
    """What is needed to construct engines."""

    paths: AppPaths
    settings: Settings
    runner: ProcessRunner
    redactor: Redactor


EngineFactory = Callable[[EngineContext], Sequence[Executor]]
"""Replaces configured routing with a fixed list of engines."""


class Engines:
    def __init__(
        self,
        context: EngineContext,
        secrets: SecretStore,
        agents: AgentRegistry,
        fixed: EngineFactory | None = None,
    ) -> None:
        self._context = context
        self._agents = agents
        self.secrets = secrets
        self.specs: dict[str, ProviderSpec] = provider_specs(context.settings.providers)
        self.fixed: tuple[Executor, ...] | None = tuple(fixed(context)) if fixed else None
        self._providers: dict[str, ModelProvider] = {}

    def reconfigure(self, settings: Settings) -> None:
        """Use new settings for every engine built from now on."""
        self._context = replace(self._context, settings=settings)
        self.specs = provider_specs(settings.providers)
        self._providers.clear()

    @property
    def backends(self) -> list[str]:
        extra = {engine.backend_id for engine in self.fixed or ()}
        return sorted({CLAUDE_CODE, *self.specs, *extra})

    def spec(self, name: str) -> ProviderSpec:
        if name not in self.specs:
            raise NotFoundError(
                f"unknown provider {name!r}; known: {', '.join(sorted(self.specs))}"
            )
        return self.specs[name]

    def has_key(self, spec: ProviderSpec) -> bool:
        return spec.key_account is not None and self.secrets.get(spec.key_account) is not None

    def provider(self, name: str) -> ModelProvider:
        if name not in self._providers:
            context = BuildContext(self._context.redactor, self.secrets)
            self._providers[name] = build_provider(self.spec(name), context)
        return self._providers[name]

    def build(self, preference: str) -> Executor | str:
        """The engine for ``backend[:model]``, or the reason there is none."""
        backend, _, model = preference.partition(":")
        context, settings = self._context, self._context.settings
        if backend == CLAUDE_CODE:
            return ClaudeCodeExecutor(
                context.runner,
                context.redactor,
                context.paths.runs,
                max_sessions=settings.limits.max_claude_sessions,
                max_turns=settings.claude.max_turns,
                model=model or settings.claude.model,
            )
        try:
            spec = self.spec(backend)
            if not model:
                return f"name a model, for example {backend}:MODEL"
            if spec.requires_key and not self.has_key(spec):
                return f"no API key saved; run: foreman provider set-key {backend}"
            provider = self.provider(backend)
        except ForemanError as error:
            return str(error)
        price = settings.prices.get(preference)
        return ModelAgentExecutor(
            provider,
            model,
            context.paths.sessions,
            context.redactor,
            max_turns=settings.model_agent.max_turns,
            max_sessions=spec.max_sessions,
            price=Price(price.input_per_million, price.output_per_million) if price else None,
        )

    def router(self, using: str | None = None) -> Router:
        """Your configured preferences, or just ``using`` if given."""
        if self.fixed is not None and using is None:
            return ListRouter(self.fixed)
        settings = self._context.settings
        if using is not None:
            return PreferenceRouter((using,), {}, self.build)
        by_agent = preferences_for(settings, self._agents)
        return PreferenceRouter(settings.routing.default, by_agent, self.build)
