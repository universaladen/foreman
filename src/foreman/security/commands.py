"""What a command may be, judged from its words alone. Nothing here runs anything.

Three outcomes: some programs are refused outright, installing packages is flagged so
you know what approving it means, and everything else is ordinary. Ordinary does not
mean harmless: ``python -c`` can do anything you can. That is why every command still
needs your approval before it runs (see ``core.approvals``).
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum


class Risk(StrEnum):
    FORBIDDEN = "forbidden"
    INSTALLS = "installs"
    ORDINARY = "ordinary"


@dataclass(frozen=True)
class Verdict:
    risk: Risk
    reason: str

    @property
    def forbidden(self) -> bool:
        return self.risk is Risk.FORBIDDEN


def _names(text: str) -> frozenset[str]:
    return frozenset(text.split())


_REFUSED: tuple[tuple[str, frozenset[str]], ...] = (
    ("a shell, which can run anything", _names("cmd powershell pwsh bash sh zsh fish wsl nu")),
    ("a script host", _names("wscript cscript mshta rundll32 regsvr32 installutil")),
    (
        "a download or remote access tool",
        _names("curl wget bitsadmin certutil ftp tftp ssh scp sftp telnet nc ncat"),
    ),
    ("a system installer", _names("msiexec winget choco scoop dism")),
    ("a way to gain more rights", _names("runas sudo gsudo psexec doas")),
    (
        "a tool that changes Windows itself",
        _names(
            "schtasks at reg regedit sc net net1 netsh bcdedit diskpart format cipher "
            "vssadmin wmic takeown icacls shutdown taskkill mountvol fsutil wevtutil"
        ),
    ),
    ("a command that deletes files", _names("rm del erase rmdir rd shred")),
    ("a wrapper that hides what runs", _names("env xargs nohup start conhost forfiles")),
)

_SCRIPT_SUFFIXES = (".ps1", ".psm1", ".vbs", ".vbe", ".wsf", ".wsh", ".hta", ".scr", ".msi", ".reg")
_EXTENSIONS = (".exe", ".cmd", ".bat", ".com")
_VERSION = re.compile(r"^(python|pythonw|pip)[0-9.]*$")

# Programs that fetch and run packages whatever their arguments.
_FETCHERS = _names("uvx npx pipx bunx")
# Program -> first arguments that install packages.
_INSTALLING: dict[str, frozenset[str]] = {
    "pip": _names("install download wheel"),
    "uv": _names("add sync pip tool"),
    "npm": _names("install i ci add update exec"),
    "pnpm": _names("install i add update dlx exec"),
    "yarn": _names("install add upgrade dlx"),
    "bun": _names("install i add update x"),
    "poetry": _names("install add update"),
    "cargo": _names("install add fetch update"),
    "gem": _names("install update"),
    "bundle": _names("install update add"),
    "go": _names("install get"),
    "dotnet": _names("add restore tool"),
    "conda": _names("install create update"),
}
_GIT_REFUSED = _names("push remote config clone fetch pull submodule filter-branch daemon")


def program_name(command: str) -> str:
    """The bare program: no folder, no extension, no version suffix, lower case."""
    name = command.strip().replace("\\", "/").rsplit("/", 1)[-1].lower().rstrip(". ")
    for extension in _EXTENSIONS:
        name = name.removesuffix(extension)
    if match := _VERSION.match(name):
        name = "python" if match.group(1).startswith("python") else "pip"
    return name


def _module_run(argv: Sequence[str]) -> tuple[str, Sequence[str]] | None:
    """``python -m pip install`` is pip being run: return (module, its arguments)."""
    for index, argument in enumerate(argv[1:], 1):
        if argument == "-m" and index + 1 < len(argv):
            return argv[index + 1].lower(), argv[index + 2 :]
        if argument == "-c" or not argument.startswith("-"):
            return None
    return None


def _first_word(arguments: Sequence[str]) -> str:
    return next((a.lower() for a in arguments if not a.startswith("-")), "")


def classify(argv: Sequence[str]) -> Verdict:
    if not argv or not argv[0].strip():
        return Verdict(Risk.FORBIDDEN, "there is no program to run")
    raw = argv[0].strip().lower().rstrip(". ")
    if raw.startswith(("\\\\", "//")):
        return Verdict(Risk.FORBIDDEN, "it runs a program from a network location")
    if raw.endswith(_SCRIPT_SUFFIXES):
        return Verdict(Risk.FORBIDDEN, "it runs a Windows script or installer file")
    name = program_name(argv[0])
    for reason, programs in _REFUSED:
        if name in programs:
            return Verdict(Risk.FORBIDDEN, f"'{name}' is {reason}")
    arguments = argv[1:]
    if name in ("python", "py") and (module := _module_run(argv)):
        name, arguments = module
        if name in ("http.server", "ensurepip"):
            return Verdict(Risk.FORBIDDEN, f"'-m {name}' serves files or installs software")
    if name == "git":
        word = _git_subcommand(arguments)
        if word in _GIT_REFUSED:
            return Verdict(Risk.FORBIDDEN, f"'git {word}' reaches other places or changes settings")
    if name in _FETCHERS:
        return Verdict(Risk.INSTALLS, f"'{name}' downloads packages and runs them")
    if _first_word(arguments) in _INSTALLING.get(name, frozenset()):
        return Verdict(Risk.INSTALLS, "it installs packages, which runs code from the internet")
    if any(a in ("-c", "-e", "--eval") for a in arguments) and name in ("python", "py", "node"):
        return Verdict(Risk.ORDINARY, "it runs code written in the command itself")
    return Verdict(Risk.ORDINARY, "it runs a program with your rights")


def _git_subcommand(arguments: Sequence[str]) -> str:
    """The word after git's own options (``-c key=value`` and ``-C folder`` take a value)."""
    skip = False
    for argument in arguments:
        if skip:
            skip = False
        elif argument in ("-c", "-C", "--git-dir", "--work-tree"):
            if argument == "-c":
                return "config"  # sets configuration, which can name programs to run
            skip = True
        elif not argument.startswith("-"):
            return argument.lower()
    return ""
