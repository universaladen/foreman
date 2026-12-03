"""Change Foreman's settings: validate, save to config.toml and apply at once."""

from collections.abc import Callable
from pathlib import Path

from pydantic import ValidationError

from foreman.config.settings import ProviderSettings, Settings, load_settings, save_settings
from foreman.domain.errors import ConfigError, NotFoundError

Change = Callable[[Settings], Settings]


def _describe(error: ValidationError) -> str:
    """What is wrong, without echoing values (they may be credentials)."""
    return "; ".join(
        f"{'.'.join(str(part) for part in item['loc']) or 'settings'}: {item['msg']}"
        for item in error.errors(include_input=False, include_url=False)
    )


class SettingsService:
    def __init__(self, path: Path, apply: Callable[[Settings], None]) -> None:
        self._path = path
        self._apply = apply

    @property
    def path(self) -> Path:
        return self._path

    def current(self) -> Settings:
        """What the settings file says now (it may have been edited by hand)."""
        return load_settings(self._path)

    def update(self, change: Change) -> Settings:
        """Apply ``change`` to the saved settings, save the result and start using it.

        The file is not touched if the new settings are invalid. The old file is kept
        as ``config.toml.bak``, because comments in it are not preserved.
        """
        try:
            new = change(self.current())
        except ValidationError as error:
            raise ConfigError(f"those settings are not valid: {_describe(error)}") from None
        save_settings(self._path, new)
        self._apply(new)
        return new

    def add_provider(self, name: str, base_url: str, type: str = "openai-compatible") -> Settings:
        """Add a service that speaks an existing provider type, such as an OpenAI-style server."""

        def change(settings: Settings) -> Settings:
            if name in settings.providers:
                raise ConfigError(f"a provider named {name!r} is already configured")
            added = ProviderSettings(type=type, base_url=base_url)
            return settings.evolve(providers={**settings.providers, name: added})

        return self.update(change)

    def remove_provider(self, name: str) -> Settings:
        """Remove a provider you added. Built-in providers cannot be removed."""

        def change(settings: Settings) -> Settings:
            if name not in settings.providers:
                raise NotFoundError(f"{name!r} is not in your settings; built-in providers stay")
            return settings.evolve(
                providers={key: value for key, value in settings.providers.items() if key != name}
            )

        return self.update(change)
