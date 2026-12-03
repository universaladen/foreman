"""Which providers exist and how to build them.

Adding a service with a compatible API needs only settings. Adding a new kind of
API needs a plugin: a package exposing a factory in the ``foreman.providers``
entry point group. Plugins run with Foreman's full rights.
"""

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from importlib.metadata import entry_points

from foreman.config.settings import ProviderSettings
from foreman.domain.errors import AuthenticationError, ConfigError
from foreman.domain.provider import ModelProvider
from foreman.providers.anthropic import API_VERSION, AnthropicProvider
from foreman.providers.http import ApiClient, check_base_url, is_loopback
from foreman.providers.ollama import OllamaProvider
from foreman.providers.openai_compat import OpenAICompatibleProvider
from foreman.security.credentials import SecretStore, account
from foreman.security.redaction import Redactor

log = logging.getLogger(__name__)

ENTRY_POINT_GROUP = "foreman.providers"
RESERVED = "claude-code"


@dataclass(frozen=True)
class ProviderSpec:
    """A configured provider, ready to be built."""

    name: str
    type: str
    base_url: str | None
    requires_key: bool
    settings: ProviderSettings

    @property
    def max_sessions(self) -> int:
        # A local model shares one graphics card; hosted services take more.
        if self.settings.max_sessions:
            return self.settings.max_sessions
        return 1 if self.type == "ollama" else 2

    @property
    def key_account(self) -> str | None:
        """The Credential Manager entry for this provider at its current address."""
        if self.base_url is None:
            return None
        return account(self.name, check_base_url(self.base_url)[1])


@dataclass(frozen=True)
class BuildContext:
    redactor: Redactor
    secrets: SecretStore


Factory = Callable[[ProviderSpec, BuildContext], ModelProvider]

_PRESETS: dict[str, tuple[str, str | None, bool]] = {
    # name: (type, base address, needs a key)
    "anthropic": ("anthropic", "https://api.anthropic.com", True),
    "deepseek": ("openai-compatible", "https://api.deepseek.com", True),
    "gemini": (
        "openai-compatible",
        "https://generativelanguage.googleapis.com/v1beta/openai",
        True,
    ),
    "moonshot": ("openai-compatible", "https://api.moonshot.ai/v1", True),
    "ollama": ("ollama", "http://127.0.0.1:11434", False),
    "ollama-cloud": ("ollama", "http://127.0.0.1:11434", False),
    "openai": ("openai-compatible", "https://api.openai.com/v1", True),
    # Alibaba gives each workspace its own address, so there is no default.
    "qwen": ("openai-compatible", None, True),
}


def provider_specs(settings: Mapping[str, ProviderSettings]) -> dict[str, ProviderSpec]:
    """Built-in providers with your overrides, followed by the ones you defined."""
    specs = {}
    for name in sorted({*_PRESETS, *settings}):
        if name == RESERVED:
            raise ConfigError(f"'{RESERVED}' is configured in the [claude] section")
        own = settings.get(name, ProviderSettings())
        preset = _PRESETS.get(name)
        if preset is None:
            if own.type is None:
                raise ConfigError(f"provider '{name}' needs a 'type'")
            kind, url, needs_key = own.type, own.base_url, True
        else:
            kind, url, needs_key = preset
            if own.type not in (None, kind):
                raise ConfigError(f"the type of the built-in provider '{name}' cannot be changed")
            url = own.base_url or url
        if own.requires_key is not None:
            needs_key = own.requires_key
        elif preset is None and url and is_loopback(url):
            needs_key = False
        specs[name] = ProviderSpec(name, kind, url, needs_key, own)
    return specs


def _client(spec: ProviderSpec, context: BuildContext) -> ApiClient:
    if spec.base_url is None:
        raise ConfigError(f"set base_url under [providers.{spec.name}] in config.toml")

    def headers() -> dict[str, str]:
        result: dict[str, str] = {}
        if spec.type == "anthropic":
            result["anthropic-version"] = API_VERSION
            if spec.settings.workspace_id:
                result["anthropic-workspace-id"] = spec.settings.workspace_id
        if spec.requires_key:
            name = spec.key_account
            key = context.secrets.get(name) if name else None
            if not key:
                raise AuthenticationError(
                    f"no API key saved; run: foreman provider set-key {spec.name}",
                    backend_id=spec.name,
                )
            result["authorization"] = f"Bearer {key}"
        return result

    return ApiClient(
        spec.name,
        spec.base_url,
        context.redactor,
        headers=headers,
        timeout_seconds=spec.settings.timeout_seconds,
    )


def _openai_compatible(spec: ProviderSpec, context: BuildContext) -> ModelProvider:
    return OpenAICompatibleProvider(
        _client(spec, context),
        context_tokens=spec.settings.context_tokens,
        max_output_tokens=spec.settings.max_output_tokens,
        # OpenAI's newer models reject the older field name.
        output_limit_field="max_completion_tokens" if spec.name == "openai" else "max_tokens",
    )


def _anthropic(spec: ProviderSpec, context: BuildContext) -> ModelProvider:
    return AnthropicProvider(
        _client(spec, context),
        context_tokens=spec.settings.context_tokens,
        max_output_tokens=spec.settings.max_output_tokens,
    )


def _ollama(spec: ProviderSpec, context: BuildContext) -> ModelProvider:
    return OllamaProvider(
        _client(spec, context),
        cloud=spec.name == "ollama-cloud",
        context_tokens=spec.settings.context_tokens,
        max_output_tokens=spec.settings.max_output_tokens,
        think=spec.settings.think,
    )


_BUILT_IN: dict[str, Factory] = {
    "anthropic": _anthropic,
    "ollama": _ollama,
    "openai-compatible": _openai_compatible,
}


def factories() -> dict[str, Factory]:
    """Built-in adapter types plus those from installed plugins."""
    found = dict(_BUILT_IN)
    for entry in entry_points(group=ENTRY_POINT_GROUP):
        if entry.name in found:
            log.warning("ignoring plugin '%s': that provider type already exists", entry.name)
            continue
        try:
            factory = entry.load()
        except Exception:
            log.exception("could not load provider plugin '%s'", entry.name)
            continue
        if not callable(factory):
            log.warning("ignoring plugin '%s': it is not a factory", entry.name)
            continue
        found[entry.name] = factory
    return found


def build_provider(spec: ProviderSpec, context: BuildContext) -> ModelProvider:
    factory = factories().get(spec.type)
    if factory is None:
        raise ConfigError(f"provider '{spec.name}' has unknown type '{spec.type}'")
    return factory(spec, context)
