"""Example provider plugin: an OpenAI-style service that expects its key in ``x-api-key``.

See docs/plugins.md. A package registers the factory like this::

    [project.entry-points."foreman.providers"]
    x-api-key = "my_package.provider:create"

and a user selects it in config.toml::

    [providers.myservice]
    type = "x-api-key"
    base_url = "https://api.example.com/v1"
"""

from foreman.domain.errors import AuthenticationError, ConfigError
from foreman.domain.provider import ModelProvider
from foreman.providers.catalog import BuildContext, ProviderSpec
from foreman.providers.http import ApiClient
from foreman.providers.openai_compat import OpenAICompatibleProvider


def create(spec: ProviderSpec, context: BuildContext) -> ModelProvider:
    if spec.base_url is None:
        raise ConfigError(f"set base_url under [providers.{spec.name}]")

    def headers() -> dict[str, str]:
        # Read the key for each request, so a newly saved key is picked up.
        key = context.secrets.get(spec.key_account) if spec.key_account else None
        if not key:
            raise AuthenticationError(
                f"no API key saved; run: foreman provider set-key {spec.name}",
                backend_id=spec.name,
            )
        return {"x-api-key": key}

    client = ApiClient(
        spec.name,
        spec.base_url,
        context.redactor,
        headers=headers,
        timeout_seconds=spec.settings.timeout_seconds,
    )
    return OpenAICompatibleProvider(client, context_tokens=spec.settings.context_tokens)
