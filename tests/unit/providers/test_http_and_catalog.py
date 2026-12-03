import asyncio
import runpy
from collections.abc import Mapping
from importlib.metadata import EntryPoint
from pathlib import Path
from typing import Any

import pytest
from keyring.errors import KeyringError

from foreman.config.settings import ProviderSettings
from foreman.domain.errors import (
    AuthenticationError,
    BackendTimeoutError,
    BackendUnavailableError,
    ConfigError,
    RateLimitError,
)
from foreman.providers import catalog
from foreman.providers.catalog import BuildContext, ProviderSpec, build_provider, provider_specs
from foreman.providers.http import ApiClient, check_base_url, is_loopback
from foreman.security.credentials import SecretStore, account
from foreman.security.redaction import REDACTED, Redactor
from web_stub import MemoryVault, Reply, web_stub

KEY = "opaque-key-" + "Q7w" * 10


class Waits:
    def __init__(self) -> None:
        self.seconds: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.seconds.append(seconds)


def client(
    url: str, waits: Waits | None = None, headers: Mapping[str, str] | None = None, **extra: Any
) -> ApiClient:
    return ApiClient(
        "test",
        url,
        Redactor(),
        headers=lambda: headers or {},
        sleep=waits or Waits(),
        **extra,
    )


def get(api: ApiClient) -> dict[str, Any]:
    return asyncio.run(api.request("GET", "/x"))


# Addresses


@pytest.mark.parametrize(
    ("url", "local"),
    [
        ("http://127.0.0.1:1", True),
        ("http://localhost", True),
        ("http://app.localhost", True),
        ("http://[::1]:5", True),
        ("https://api.openai.com", False),
        ("http://127.0.0.1.example.com", False),
        ("http://10.0.0.1", False),
    ],
)
def test_only_this_computer_counts_as_local(url: str, local: bool) -> None:
    assert is_loopback(url) is local


@pytest.mark.parametrize(
    "url",
    [
        "http://api.example.com",
        "ftp://example.com",
        "example.com",
        "https://user:pass@example.com",
        "https://example.com/v1?key=1",
        "https://example.com/#x",
    ],
)
def test_unsafe_addresses_are_refused(url: str) -> None:
    with pytest.raises(ConfigError):
        check_base_url(url)


def test_addresses_are_normalised() -> None:
    assert check_base_url("https://Example.com:8/v1/") == (
        "https://Example.com:8/v1",
        "Example.com:8",
    )


# Retrying


def test_brief_failures_are_retried_with_growing_waits() -> None:
    waits = Waits()
    with web_stub() as stub:
        stub.replies = [Reply(status=503), Reply(status=500), Reply({"ok": 1})]
        assert get(client(stub.url, waits)) == {"ok": 1}
    assert waits.seconds == [1.0, 2.0]


def test_the_server_decides_the_wait_when_it_says() -> None:
    waits = Waits()
    with web_stub() as stub:
        stub.replies = [Reply(status=429, headers={"retry-after": "7"}), Reply({"ok": 1})]
        get(client(stub.url, waits))
    assert waits.seconds == [7.0]


def test_a_long_wait_is_left_to_the_scheduler() -> None:
    waits = Waits()
    with web_stub() as stub:
        stub.replies = [Reply(status=429, headers={"retry-after": "3600"})]
        with pytest.raises(RateLimitError) as caught:
            get(client(stub.url, waits))
    assert caught.value.retry_after_seconds == 3600
    assert waits.seconds == []
    assert len(stub.received) == 1


@pytest.mark.parametrize("header", ["soon", "-1"])
def test_an_unusable_wait_is_ignored(header: str) -> None:
    waits = Waits()
    with web_stub() as stub:
        stub.replies = [Reply(status=429, headers={"retry-after": header})] * 3
        with pytest.raises(RateLimitError) as caught:
            get(client(stub.url, waits))
    assert caught.value.retry_after_seconds is None
    assert waits.seconds == [1.0, 2.0]


def test_permanent_failures_are_not_retried() -> None:
    with web_stub() as stub:
        stub.replies = [Reply({"error": "no"}, status=401)]
        with pytest.raises(AuthenticationError, match="401: no"):
            get(client(stub.url))
    assert len(stub.received) == 1


def test_nobody_listening_is_unavailable() -> None:
    with web_stub() as stub:
        url = stub.url
    waits = Waits()
    with pytest.raises(BackendUnavailableError, match=r"cannot connect|failed"):
        get(client(url, waits))


def test_slow_answers_time_out_without_repeating_the_work() -> None:
    with web_stub() as stub:
        stub.replies = [Reply(delay=30)]
        with pytest.raises(BackendTimeoutError):
            get(client(stub.url, timeout_seconds=0.5))
        assert len(stub.received) == 1


def test_redirects_are_never_followed() -> None:
    with web_stub() as stub, web_stub() as elsewhere:
        stub.replies = [Reply(status=307, headers={"location": elsewhere.url + "/steal"})]
        with pytest.raises(BackendUnavailableError, match="redirect"):
            get(client(stub.url, headers={"authorization": "Bearer " + KEY}))
        assert elsewhere.received == []


def test_proxy_settings_in_the_environment_are_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    with web_stub() as stub, web_stub() as proxy:
        for name in ("HTTP_PROXY", "http_proxy", "ALL_PROXY"):
            monkeypatch.setenv(name, proxy.url)
        monkeypatch.delenv("NO_PROXY", raising=False)
        stub.replies = [Reply({"ok": 1})]
        assert get(client(stub.url)) == {"ok": 1}
        assert proxy.received == []


@pytest.mark.parametrize("raw", [b"<html>", b"[1]", b""])
def test_replies_that_are_not_objects_are_refused(raw: bytes) -> None:
    with web_stub() as stub:
        stub.replies = [Reply(raw=raw)]
        with pytest.raises(BackendUnavailableError, match="not a JSON object"):
            get(client(stub.url))


def test_error_text_is_redacted_and_bounded() -> None:
    secret = "sk-" + "Ab9" * 14
    with web_stub() as stub:
        stub.replies = [Reply(raw=f"bad {secret} ".encode() + b"x" * 5000, status=400)]
        with pytest.raises(Exception) as caught:
            get(client(stub.url))
    assert secret not in str(caught.value)
    assert REDACTED in str(caught.value)
    assert len(str(caught.value)) <= 500


# Catalogue


def test_built_in_providers_need_no_settings() -> None:
    specs = provider_specs({})
    assert {"anthropic", "deepseek", "gemini", "moonshot", "ollama", "openai", "qwen"} <= set(specs)
    assert specs["deepseek"].key_account == "deepseek@api.deepseek.com"
    assert not specs["ollama"].requires_key
    assert (specs["ollama"].max_sessions, specs["openai"].max_sessions) == (1, 2)
    assert specs["qwen"].key_account is None


def test_changing_an_address_changes_which_key_applies() -> None:
    moved = provider_specs({"openai": ProviderSettings(base_url="https://evil.example/v1")})
    assert moved["openai"].key_account == "openai@evil.example"


def test_new_compatible_services_need_only_settings() -> None:
    specs = provider_specs(
        {
            "lab": ProviderSettings(
                type="openai-compatible", base_url="http://localhost:8000/v1", max_sessions=5
            ),
            "farm": ProviderSettings(type="openai-compatible", base_url="https://farm.example"),
        }
    )
    assert (specs["lab"].requires_key, specs["lab"].max_sessions) == (False, 5)
    assert specs["farm"].requires_key


@pytest.mark.parametrize(
    ("settings", "message"),
    [
        ({"new": ProviderSettings()}, "needs a 'type'"),
        ({"openai": ProviderSettings(type="ollama")}, "cannot be changed"),
        ({"claude-code": ProviderSettings()}, r"\[claude\]"),
    ],
)
def test_contradictory_settings_are_refused(
    settings: dict[str, ProviderSettings], message: str
) -> None:
    with pytest.raises(ConfigError, match=message):
        provider_specs(settings)


def context(vault: MemoryVault | None = None) -> BuildContext:
    redactor = Redactor()
    return BuildContext(redactor, SecretStore(redactor, vault or MemoryVault()))


@pytest.mark.parametrize(
    ("name", "settings", "message"),
    [
        ("qwen", ProviderSettings(), "set base_url"),
        ("x", ProviderSettings(type="no-such-type", base_url="https://x"), "unknown type"),
        ("ollama", ProviderSettings(base_url="https://elsewhere.example"), "this computer"),
    ],
)
def test_unbuildable_providers_explain_why(
    name: str, settings: ProviderSettings, message: str
) -> None:
    spec = provider_specs({name: settings})[name]
    with pytest.raises(ConfigError, match=message):
        build_provider(spec, context())


def test_a_missing_key_is_a_sign_in_problem() -> None:
    provider = build_provider(provider_specs({})["deepseek"], context())
    with pytest.raises(AuthenticationError, match="set-key deepseek"):
        asyncio.run(provider.list_models())


# Plugins


def plugin_factory(spec: ProviderSpec, build: BuildContext) -> Any:
    return ("built by plugin", spec.name)


def test_plugins_add_provider_types(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    group = catalog.ENTRY_POINT_GROUP
    here = __name__
    entries = [
        EntryPoint("my-type", f"{here}:plugin_factory", group),
        EntryPoint("ollama", f"{here}:plugin_factory", group),
        EntryPoint("broken", "no.such.module:thing", group),
        EntryPoint("not-callable", f"{here}:KEY", group),
    ]
    monkeypatch.setattr(catalog, "entry_points", lambda group: entries)
    found = catalog.factories()
    assert found["my-type"] is plugin_factory
    assert found["ollama"] is not plugin_factory
    assert "broken" not in found and "not-callable" not in found
    assert "already exists" in caplog.text
    assert "could not load" in caplog.text
    spec = provider_specs({"mine": ProviderSettings(type="my-type")})["mine"]
    built: object = build_provider(spec, context())
    assert built == ("built by plugin", "mine")


def test_the_documented_example_plugin_works() -> None:
    path = Path(__file__).parents[3] / "examples" / "provider_plugin.py"
    example = runpy.run_path(str(path))
    build = context(vault := MemoryVault())
    with web_stub() as stub:
        stub.routes["/models"] = Reply({"data": [{"id": "m"}]})
        settings = ProviderSettings(type="x-api-key", base_url=stub.url, requires_key=True)
        spec = provider_specs({"myservice": settings})["myservice"]
        provider = example["create"](spec, build)
        with pytest.raises(AuthenticationError, match="set-key myservice"):
            asyncio.run(provider.list_models())
        assert spec.key_account
        build.secrets.set(spec.key_account, KEY)
        assert asyncio.run(provider.list_models()) == ["m"]
        assert stub.received[-1].headers["x-api-key"] == KEY
    assert vault.saved


# Credentials


def test_keys_are_stored_per_server_and_redacted_once_loaded() -> None:
    vault, redactor = MemoryVault(), Redactor()
    store = SecretStore(redactor, vault)
    name = account("lab", "Example.COM")
    assert name == "lab@example.com"
    assert store.get(name) is None
    store.set(name, f"  {KEY}\n")
    assert vault.saved == {("Foreman", name): KEY}
    fresh = Redactor()
    assert SecretStore(fresh, vault).get(name) == KEY
    assert fresh.redact_text(f"it was {KEY}") == f"it was {REDACTED}"
    assert store.delete(name)
    assert not store.delete(name)


@pytest.mark.parametrize("value", ["", "short", "has space in the middle", "line\nbreak-key-123"])
def test_things_that_are_not_keys_are_refused(value: str) -> None:
    with pytest.raises(ConfigError, match="does not look like"):
        SecretStore(Redactor(), MemoryVault()).set("a@b", value)


def test_vault_failures_never_quote_the_key() -> None:
    class Broken(MemoryVault):
        def get_password(self, service: str, username: str) -> str | None:
            raise KeyringError(KEY)

        def set_password(self, service: str, username: str, password: str) -> None:
            raise OSError(password)

        def delete_password(self, service: str, username: str) -> None:
            raise OSError(KEY)

    store = SecretStore(Redactor(), Broken())
    for action in (
        lambda: store.get("a@b"),
        lambda: store.set("a@b", KEY),
        lambda: store.delete("a@b"),
    ):
        with pytest.raises(ConfigError) as caught:
            action()
        assert KEY not in str(caught.value)
        assert caught.value.__suppress_context__


def test_the_real_store_is_windows_credential_manager() -> None:
    store = SecretStore(Redactor())
    assert type(store._store).__name__ == "WinVaultKeyring"
