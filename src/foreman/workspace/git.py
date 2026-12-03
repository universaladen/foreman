"""A thin, hardened wrapper around the git command."""

import os
import subprocess
from collections.abc import Mapping
from pathlib import Path

from foreman.domain.errors import WorkspaceError
from foreman.tools.environment import ProgramError, child_environment, resolve_program

_TIMEOUT_SECONDS = 300

_SETTINGS = (
    # Repository hooks and file-system monitors run arbitrary programs.
    f"core.hooksPath={os.devnull}",
    "core.fsmonitor=false",
    "core.longpaths=true",
    # Checkpoint commits are Foreman's own and must never wait for a passphrase.
    "commit.gpgsign=false",
    "user.name=Foreman",
    "user.email=foreman@localhost",
)


class Git:
    def __init__(self, environ: Mapping[str, str] | None = None) -> None:
        self._environ = environ

    def attempt(self, *args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
        """Run git and return the result whatever the exit code."""
        env = child_environment(self._environ)
        env["GIT_TERMINAL_PROMPT"] = "0"
        options = [part for setting in _SETTINGS for part in ("-c", setting)]
        try:
            program = resolve_program(("git",), env, cwd)
            return subprocess.run(  # noqa: S603 - resolved program, no shell
                [program, *options, *args],
                cwd=cwd,
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                encoding="utf-8",
                errors="surrogateescape",
                timeout=_TIMEOUT_SECONDS,
                creationflags=subprocess.CREATE_NO_WINDOW,
                check=False,
            )
        except subprocess.TimeoutExpired as error:
            raise WorkspaceError(f"git {_command(args)} took too long") from error
        except (ProgramError, OSError) as error:
            raise WorkspaceError(f"cannot run git: {error}") from error

    def run(self, *args: str, cwd: Path) -> str:
        """Run git, raising :class:`WorkspaceError` if it fails."""
        result = self.attempt(*args, cwd=cwd)
        if result.returncode != 0:
            reason = (result.stderr or result.stdout).strip()
            raise WorkspaceError(f"git {_command(args)} failed: {reason}")
        return result.stdout.strip("\n")


def _command(args: tuple[str, ...]) -> str:
    """The subcommand name, skipping location options."""
    return next((arg for arg in args if not arg.startswith("-")), "")
