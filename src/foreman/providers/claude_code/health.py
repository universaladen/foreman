"""Is Claude Code ready to be used?

``claude auth status`` only reports the stored sign-in. An account can look
signed in and still be refused by the service, so a live check sends one very
small request and reports what actually happens.
"""

import json
import re
from collections.abc import Mapping
from pathlib import Path

from foreman.domain.backend import HealthState, HealthStatus
from foreman.domain.errors import AuthenticationError, BackendError, RateLimitError
from foreman.providers.claude_code import BACKEND_ID
from foreman.providers.claude_code.stream import ErrorNotice, Outcome, failure, parse_line
from foreman.tools.process import ProcessRunner

MINIMUM_VERSION = (2, 1, 295)
"""The first version whose hooks can block when they fail."""

_VERSION = re.compile(r"(\d+)\.(\d+)\.(\d+)")
_STATUS_SECONDS = 60


async def installed_version(runner: ProcessRunner, cwd: Path) -> tuple[int, int, int] | None:
    result = await runner.run(("claude", "--version"), cwd=cwd, timeout_seconds=_STATUS_SECONDS)
    found = _VERSION.search(result.output) if result.exit_code == 0 else None
    return (int(found[1]), int(found[2]), int(found[3])) if found else None


def _status(state: HealthState, detail: str) -> HealthStatus:
    return HealthStatus(backend_id=BACKEND_ID, state=state, detail=detail)


async def check_health(
    runner: ProcessRunner,
    cwd: Path,
    *,
    live: bool = False,
    require_subscription: bool = True,
    extra_env: Mapping[str, str] | None = None,
) -> HealthStatus:
    version = await installed_version(runner, cwd)
    if version is None:
        return _status(HealthState.NOT_INSTALLED, "the 'claude' program was not found")
    name = ".".join(map(str, version))
    if version < MINIMUM_VERSION:
        return _status(HealthState.NOT_INSTALLED, f"version {name} is too old; run 'claude update'")

    if require_subscription:
        signed_in = await _signed_in(runner, cwd, extra_env)
        if isinstance(signed_in, HealthStatus):
            return signed_in
        detail = f"version {name}, signed in with a Claude {signed_in} plan"
    else:
        detail = f"version {name}"
    if not live:
        return _status(HealthState.HEALTHY, f"{detail} (not tested with a request)")
    return await _try_request(runner, cwd, detail, extra_env)


async def _signed_in(
    runner: ProcessRunner, cwd: Path, extra_env: Mapping[str, str] | None
) -> str | HealthStatus:
    """The subscription type, or the reason there is none."""
    lines: list[str] = []
    await runner.stream(
        ("claude", "--restricted", "auth", "status"),
        cwd=cwd,
        stdin="",
        on_line=lines.append,
        extra_env=extra_env,
    )
    try:
        report = json.loads("\n".join(lines))
        logged_in = report["loggedIn"] is True
        method = report.get("authMethod")
    except (ValueError, KeyError, TypeError):
        return _status(HealthState.UNAUTHENTICATED, "could not read the sign-in status")
    if not logged_in or method != "claude.ai":
        return _status(
            HealthState.UNAUTHENTICATED,
            "not signed in with a Claude account; run 'claude auth login'",
        )
    # Only the plan name is used; the report also holds account identifiers.
    return str(report.get("subscriptionType") or "paid")


async def _try_request(
    runner: ProcessRunner, cwd: Path, detail: str, extra_env: Mapping[str, str] | None
) -> HealthStatus:
    outcomes: list[Outcome] = []
    categories: list[str] = []

    def handle(line: str) -> None:
        for message in parse_line(line):
            if isinstance(message, Outcome):
                outcomes.append(message)
            elif isinstance(message, ErrorNotice):
                categories.append(message.category)

    process = await runner.stream(
        (
            "claude",
            "-p",
            "--output-format",
            "stream-json",
            "--verbose",
            "--restricted",
            "--strict-mcp-config",
            "--tools",
            "",
            "--max-turns",
            "1",
            "--model",
            "haiku",
            "--no-session-persistence",
        ),
        cwd=cwd,
        stdin="Reply with the single word OK.",
        on_line=handle,
        extra_env=extra_env,
    )
    outcome = outcomes[-1] if outcomes else None
    if outcome and not outcome.is_error:
        return _status(HealthState.HEALTHY, f"{detail}; a test request succeeded")
    error: BackendError = failure(outcome, categories[-1] if categories else None, process.errors)
    state = (
        HealthState.UNAUTHENTICATED
        if isinstance(error, AuthenticationError)
        else HealthState.RATE_LIMITED
        if isinstance(error, RateLimitError)
        else HealthState.UNREACHABLE
    )
    return _status(state, f"a test request failed: {error}")
