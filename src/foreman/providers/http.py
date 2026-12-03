"""Talk to a provider's web API: safe addresses, retries and error translation.

Redirects are never followed and system proxy variables are ignored, so a key
goes only to the server it was configured for.
"""

import asyncio
import ipaddress
import json
import logging
from collections.abc import Awaitable, Callable, Mapping
from typing import Any
from urllib.parse import urlsplit

import httpx

from foreman.domain.errors import (
    AuthenticationError,
    BackendError,
    BackendTimeoutError,
    BackendUnavailableError,
    ConfigError,
    ContextTooLargeError,
    RateLimitError,
)
from foreman.security.redaction import Redactor

log = logging.getLogger(__name__)

_ATTEMPTS = 3
_MAX_WAIT_SECONDS = 60.0
"""A longer wait is the scheduler's business: it can use another provider meanwhile."""
_CONNECT_SECONDS = 15.0
_RETRIED_STATUSES = frozenset({429, 500, 502, 503, 504, 529})
_CONTEXT_PHRASES = (
    "context length",
    "context_length_exceeded",
    "maximum context",
    "context window",
    "prompt is too long",
    "too many tokens",
)
_MESSAGE_LIMIT = 500

Sleep = Callable[[float], Awaitable[None]]


def is_loopback(url: str) -> bool:
    host = urlsplit(url).hostname or ""
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def check_base_url(url: str) -> tuple[str, str]:
    """Validate a base URL and return it without a trailing slash, with its host."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ConfigError(f"not a web address: {url!r}")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise ConfigError("a provider address must not contain credentials, '?' or '#'")
    if parts.scheme == "http" and not is_loopback(url):
        raise ConfigError(f"use https for {parts.hostname}: plain http would expose your key")
    return url.rstrip("/"), parts.netloc


def _error_text(response: httpx.Response) -> str:
    try:
        body = response.json()
        error = body.get("error", body) if isinstance(body, dict) else body
        message = error.get("message", error) if isinstance(error, dict) else error
        return str(message)
    except ValueError:
        return response.text or response.reason_phrase


def _retry_after(response: httpx.Response) -> float | None:
    try:
        seconds = float(response.headers.get("retry-after", ""))
    except ValueError:
        return None
    return seconds if seconds >= 0 else None


class ApiClient:
    def __init__(
        self,
        backend_id: str,
        base_url: str,
        redactor: Redactor,
        *,
        headers: Callable[[], Mapping[str, str]] = dict,
        timeout_seconds: float = 600,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        self.backend_id = backend_id
        self.base_url, self.host = check_base_url(base_url)
        self._redactor = redactor
        self._headers = headers
        self._timeout = httpx.Timeout(timeout_seconds, connect=_CONNECT_SECONDS)
        self._sleep = sleep

    async def request(self, method: str, path: str, body: object = None) -> dict[str, Any]:
        """Send one JSON request, retrying brief failures."""
        headers = dict(self._headers())
        async with httpx.AsyncClient(
            timeout=self._timeout, follow_redirects=False, trust_env=False
        ) as client:
            for attempt in range(1, _ATTEMPTS + 1):
                try:
                    response = await client.request(
                        method, self.base_url + path, headers=headers, json=body
                    )
                except (httpx.ConnectError, httpx.ConnectTimeout) as error:
                    # Nothing was sent, so trying again cannot repeat any work.
                    if attempt == _ATTEMPTS:
                        raise self._error(
                            BackendUnavailableError, f"cannot connect to {self.host}: {error}"
                        ) from None
                    await self._sleep(2.0 ** (attempt - 1))
                    continue
                except httpx.TimeoutException:
                    raise self._error(
                        BackendTimeoutError, f"{self.host} did not answer in time"
                    ) from None
                except httpx.HTTPError as error:
                    raise self._error(
                        BackendUnavailableError, f"connection to {self.host} failed: {error}"
                    ) from None

                if response.is_success:
                    return self._json(response)
                if response.status_code in _RETRIED_STATUSES and attempt < _ATTEMPTS:
                    asked = _retry_after(response)
                    wait = 2.0 ** (attempt - 1) if asked is None else asked
                    if wait <= _MAX_WAIT_SECONDS:
                        log.info(
                            "%s answered %d; retrying in %.0fs",
                            self.backend_id,
                            response.status_code,
                            wait,
                        )
                        await self._sleep(wait)
                        continue
                raise self._failure(response)
        raise AssertionError("unreachable")  # pragma: no cover

    def _json(self, response: httpx.Response) -> dict[str, Any]:
        try:
            data = response.json()
        except (ValueError, json.JSONDecodeError):
            data = None
        if not isinstance(data, dict):
            raise self._error(
                BackendUnavailableError, f"{self.host} sent something that is not a JSON object"
            )
        return data

    def _error(self, kind: type[BackendError], message: str) -> BackendError:
        text = self._redactor.redact_text(message)[:_MESSAGE_LIMIT]
        return kind(text, backend_id=self.backend_id)

    def _failure(self, response: httpx.Response) -> BackendError:
        status = response.status_code
        message = f"{status}: {_error_text(response)}"
        if status in (401, 402, 403):
            return self._error(AuthenticationError, message)
        if status == 429:
            text = self._redactor.redact_text(message)[:_MESSAGE_LIMIT]
            return RateLimitError(
                text, backend_id=self.backend_id, retry_after_seconds=_retry_after(response)
            )
        if status in (400, 413, 422) and any(p in message.lower() for p in _CONTEXT_PHRASES):
            return self._error(ContextTooLargeError, message)
        if status == 404 or status >= 500:
            # A wrong model or address will not fix itself by trying the task again.
            return self._error(BackendUnavailableError, message)
        if 300 <= status < 400:
            return self._error(
                BackendUnavailableError, f"{self.host} tried to redirect the request ({status})"
            )
        return self._error(BackendError, message)
