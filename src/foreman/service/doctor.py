"""Is this computer ready to run Foreman? What is missing, and what is optional."""

import importlib.util
import platform
import re
from dataclasses import dataclass
from enum import StrEnum

from foreman import __version__
from foreman.config.paths import AppPaths
from foreman.domain.backend import HealthState, HealthStatus
from foreman.domain.errors import ForemanError
from foreman.tools import frozen, privileges
from foreman.tools.process import ProcessRunner

_TIMEOUT = 30
_VERSION = re.compile(r"\d+\.\d+(?:\.\d+)?")
_MINIMUM_GIT = (2, 38)


class Level(StrEnum):
    OK = "ok"
    OPTIONAL = "optional"
    """Missing, but only needed for some features."""
    WARNING = "warning"
    MISSING = "missing"
    """Foreman cannot work without it."""


@dataclass(frozen=True)
class Finding:
    name: str
    level: Level
    detail: str


async def _version_of(runner: ProcessRunner, paths: AppPaths, *argv: str) -> str | None:
    result = await runner.run(argv, cwd=paths.root, timeout_seconds=_TIMEOUT)
    if result.exit_code != 0:
        return None
    found = _VERSION.search(result.output)
    return found.group(0) if found else result.output.strip().splitlines()[0]


async def _git(runner: ProcessRunner, paths: AppPaths) -> Finding:
    version = await _version_of(runner, paths, "git", "--version")
    if version is None:
        return Finding("Git", Level.MISSING, "install Git for Windows, then try again")
    numbers = tuple(int(part) for part in version.split(".")[:2])
    if numbers < _MINIMUM_GIT:
        return Finding("Git", Level.WARNING, f"{version}; developed with 2.39 or newer")
    return Finding("Git", Level.OK, version)


async def _optional(
    runner: ProcessRunner, paths: AppPaths, name: str, why: str, *argv: str
) -> Finding:
    version = await _version_of(runner, paths, *argv)
    if version is None:
        return Finding(name, Level.OPTIONAL, f"not available; needed {why}")
    return Finding(name, Level.OK, version)


def _key_store(probe: object) -> Finding:
    try:
        probe()  # type: ignore[operator]
    except Exception as error:
        return Finding(
            "Credential Manager", Level.WARNING, f"cannot be read: {type(error).__name__}"
        )
    return Finding("Credential Manager", Level.OK, "available for API keys")


def _ollama(status: HealthStatus | ForemanError) -> Finding:
    if isinstance(status, HealthStatus) and status.state is HealthState.HEALTHY:
        return Finding("Ollama", Level.OK, status.detail)
    detail = status.detail if isinstance(status, HealthStatus) else str(status)
    return Finding("Ollama", Level.OPTIONAL, f"not reachable; needed for local models ({detail})")


async def examine(
    paths: AppPaths,
    runner: ProcessRunner,
    *,
    key_probe: object,
    ollama: HealthStatus | ForemanError,
    problems: tuple[str, ...],
) -> list[Finding]:
    windows = platform.system() == "Windows"
    found = [
        Finding(
            "Windows",
            Level.OK if windows else Level.MISSING,
            platform.platform() if windows else "Foreman runs on Windows only",
        ),
        Finding(
            "Foreman",
            Level.OK,
            f"{__version__} ({'standalone program' if frozen.is_frozen() else 'Python package'})",
        ),
        Finding("Data folder", Level.OK, str(paths.root)),
        await _git(runner, paths),
        _key_store(key_probe),
        await _optional(
            runner, paths, "Claude Code", "to use your Claude plan", "claude", "--version"
        ),
        _ollama(ollama),
        await _optional(
            runner,
            paths,
            "Docker",
            "for sandboxed checks",
            "docker",
            "version",
            "--format",
            "{{.Server.Version}}",
        ),
    ]
    has_desktop = importlib.util.find_spec("PySide6") is not None
    found.append(
        Finding(
            "Desktop app",
            Level.OK if has_desktop else Level.WARNING,
            "Qt libraries present" if has_desktop else "Qt libraries are missing",
        )
    )
    if privileges.is_elevated():
        found.append(
            Finding(
                "Administrator rights",
                Level.WARNING,
                "you are running elevated; Foreman will not run engines or checks like this",
            )
        )
    found += [Finding("Agent files", Level.WARNING, problem) for problem in problems]
    return found
