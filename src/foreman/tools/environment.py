"""The environment child processes receive, and how their programs are found."""

import os
import sys
from collections.abc import Mapping
from pathlib import Path

# Only what ordinary Windows programs need. Credentials passed through
# environment variables are left behind because they are not on this list.
_ALLOWED = frozenset(
    {
        "ALLUSERSPROFILE",
        "APPDATA",
        "COMMONPROGRAMFILES",
        "COMMONPROGRAMFILES(X86)",
        "COMMONPROGRAMW6432",
        "COMPUTERNAME",
        "COMSPEC",
        "HOMEDRIVE",
        "HOMEPATH",
        "LOCALAPPDATA",
        "NUMBER_OF_PROCESSORS",
        "OS",
        "PATH",
        "PATHEXT",
        "PROCESSOR_ARCHITECTURE",
        "PROGRAMDATA",
        "PROGRAMFILES",
        "PROGRAMFILES(X86)",
        "PROGRAMW6432",
        "PUBLIC",
        "SYSTEMDRIVE",
        "SYSTEMROOT",
        "TEMP",
        "TMP",
        "USERNAME",
        "USERPROFILE",
        "WINDIR",
    }
)

_DEFAULT_EXTENSIONS = ".COM;.EXE;.BAT;.CMD"
_BATCH_SUFFIXES = frozenset({".bat", ".cmd"})
# cmd.exe reinterprets these in the arguments of a batch file.
_BATCH_UNSAFE = frozenset('&|<>^%!"\r\n')


def _own_environment_root() -> Path | None:
    """The virtual environment Foreman runs from, if any."""
    return Path(sys.prefix) if sys.prefix != sys.base_prefix else None


def _is_within(path: str, root: Path) -> bool:
    return Path(os.path.normcase(path)).is_relative_to(os.path.normcase(root))


def child_environment(
    source: Mapping[str, str] | None = None, *, exclude_root: Path | None = None
) -> dict[str, str]:
    """Return an allowlisted copy of ``source`` (the current environment by default).

    Foreman's own virtual environment is removed from ``PATH`` so that a
    project's ``python`` never silently means Foreman's.
    """
    source = os.environ if source is None else source
    env = {name.upper(): value for name, value in source.items() if name.upper() in _ALLOWED}
    excluded = exclude_root or _own_environment_root()
    # Relative entries would be resolved against an untrusted working directory.
    entries = [
        entry
        for entry in env.get("PATH", "").split(os.pathsep)
        if Path(entry).is_absolute() and not (excluded and _is_within(entry, excluded))
    ]
    env["PATH"] = os.pathsep.join(entries)
    return env


class ProgramError(ValueError):
    """The requested program cannot be launched safely."""


def resolve_program(argv: tuple[str, ...], env: Mapping[str, str], cwd: Path) -> str:
    """Find the executable for ``argv[0]``.

    A bare name is looked up on ``PATH`` only, never in the working directory,
    so a file planted in a project cannot impersonate ``git`` or ``python``.
    A name containing a separator is taken relative to ``cwd``.
    """
    name = argv[0]
    extensions = [e for e in env.get("PATHEXT", _DEFAULT_EXTENSIONS).split(os.pathsep) if e]
    if "/" in name or "\\" in name:
        bases = [cwd / name]
    else:
        bases = [Path(entry) / name for entry in env.get("PATH", "").split(os.pathsep) if entry]

    for base in bases:
        has_extension = base.suffix.upper() in (e.upper() for e in extensions)
        options = [base] if has_extension else [Path(f"{base}{e}") for e in extensions]
        for candidate in options:
            if candidate.is_file():
                if candidate.suffix.lower() in _BATCH_SUFFIXES and any(
                    _BATCH_UNSAFE & set(argument) for argument in argv[1:]
                ):
                    raise ProgramError(
                        f"{candidate.name} is a batch file; its arguments must not contain "
                        'any of & | < > ^ % ! " or line breaks'
                    )
                return str(candidate)
    raise ProgramError(f"program not found: {name}")
