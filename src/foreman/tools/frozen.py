"""Differences when Foreman runs as a standalone program (built with PyInstaller).

A standalone build has no ``python -m``: the programs are Foreman itself. And the
launcher changes where Windows looks for DLLs, which programs Foreman starts (your
project's own Python, say) must not inherit.
"""

import ctypes
import sys
from pathlib import Path

HOOK_FLAG = "--foreman-claude-hook"
"""Asks the standalone ``foreman.exe`` to act as Claude Code's tool hook."""

_CONSOLE_PROGRAM = "foreman.exe"


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def hook_command(policy_file: Path) -> tuple[str, list[str]]:
    """The program and arguments Claude Code should run to ask Foreman's policy."""
    if is_frozen():
        # Always the console program: the windowed one may have no standard streams.
        program = Path(sys.executable).with_name(_CONSOLE_PROGRAM)
        return str(program), [HOOK_FLAG, str(policy_file)]
    # -I: a file in the project can never be imported in place of a module.
    return sys.executable, ["-I", "-m", "foreman.providers.claude_code.hook", str(policy_file)]


def restore_dll_search() -> None:
    """Undo the launcher's DLL folder, so child processes search for DLLs as usual."""
    if is_frozen():
        ctypes.windll.kernel32.SetDllDirectoryW(None)  # type: ignore[attr-defined,unused-ignore]
