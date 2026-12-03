"""API keys, kept in Windows Credential Manager.

A key is stored for one provider *and* one server name. If a settings file is
changed to point somewhere else, the old key is simply not found, so it cannot
be sent to a new address by editing configuration.
"""

from typing import Protocol

from keyring.backends.Windows import WinVaultKeyring
from keyring.errors import KeyringError, PasswordDeleteError

from foreman.domain.errors import ConfigError
from foreman.security.redaction import Redactor

SERVICE = "Foreman"
_MINIMUM_KEY_LENGTH = 8


class Vault(Protocol):
    def get_password(self, service: str, username: str) -> str | None: ...

    def set_password(self, service: str, username: str, password: str) -> None: ...

    def delete_password(self, service: str, username: str) -> None: ...


def account(backend_id: str, host: str) -> str:
    return f"{backend_id}@{host.lower()}"


class SecretStore:
    def __init__(self, redactor: Redactor, vault: Vault | None = None) -> None:
        self._redactor = redactor
        self._vault = vault

    @property
    def _store(self) -> Vault:
        # Named explicitly: no configuration may substitute a plain-text store.
        if self._vault is None:
            self._vault = WinVaultKeyring()  # type: ignore[no-untyped-call]
        return self._vault

    def get(self, name: str) -> str | None:
        """Return a key, registering it so that it is redacted wherever it appears."""
        try:
            value = self._store.get_password(SERVICE, name)
        except (KeyringError, OSError) as error:
            raise ConfigError(f"cannot read Credential Manager: {type(error).__name__}") from None
        if value:
            self._redactor.register_secret(value)
        return value or None

    def set(self, name: str, value: str) -> None:
        value = value.strip()
        if len(value) < _MINIMUM_KEY_LENGTH or any(
            c.isspace() or not c.isprintable() for c in value
        ):
            raise ConfigError("that does not look like an API key")
        self._redactor.register_secret(value)
        try:
            self._store.set_password(SERVICE, name, value)
        except (KeyringError, OSError) as error:
            # The library's message could quote what it was given.
            raise ConfigError(
                f"cannot save to Credential Manager: {type(error).__name__}"
            ) from None

    def delete(self, name: str) -> bool:
        try:
            self._store.delete_password(SERVICE, name)
        except PasswordDeleteError:
            return False
        except (KeyringError, OSError) as error:
            raise ConfigError(f"cannot change Credential Manager: {type(error).__name__}") from None
        return True
