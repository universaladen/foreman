"""Decide whether an agent may use a file tool. Anything not allowed here is refused.

Paths are resolved through links before they are compared, so a link inside the
workspace cannot be used to reach outside it.
"""

import os
from collections.abc import Mapping
from pathlib import Path

from foreman.domain.base import DomainModel
from foreman.domain.scope import path_in_scope

_READ_TOOLS = frozenset({"Read"})
_WRITE_TOOLS = frozenset({"Edit", "Write"})
_SEARCH_TOOLS = frozenset({"Glob", "Grep"})

READ_ONLY_TOOLS = ("Read", "Glob", "Grep")
WRITING_TOOLS = ("Read", "Edit", "Write", "Glob", "Grep")

# Configuration that changes how git or an agent behaves.
_PROTECTED_PARTS = frozenset({".git", "git~1", ".claude", ".mcp.json"})

_SECRET_NAMES = frozenset(
    {
        ".netrc",
        ".npmrc",
        ".pypirc",
        ".credentials.json",
        "credentials.json",
        "id_dsa",
        "id_ecdsa",
        "id_ed25519",
        "id_rsa",
    }
)
_SECRET_SUFFIXES = (".key", ".p12", ".pem", ".pfx")
_ENV_EXAMPLES = (".dist", ".example", ".sample", ".template")
_NOT_SEARCHED = frozenset({".git", "node_modules", ".venv", "__pycache__"})
_SEARCH_LIMIT = 50_000


class ToolPolicy(DomainModel):
    workspace: str
    writable: bool
    scope: tuple[str, ...] = ()
    """What the task may change."""
    agent_scope: tuple[str, ...] = ()
    """What the agent may change, if limited. Writes must satisfy both; empty means no limit."""


class Decision(DomainModel):
    allow: bool
    reason: str


def _allow(reason: str = "allowed by the task's policy") -> Decision:
    return Decision(allow=True, reason=reason)


def _deny(reason: str) -> Decision:
    return Decision(allow=False, reason=reason)


def is_secret_file(name: str) -> bool:
    lowered = name.lower()
    if lowered == ".env" or lowered.startswith(".env."):
        return not lowered.endswith(_ENV_EXAMPLES)
    return lowered in _SECRET_NAMES or lowered.endswith(_SECRET_SUFFIXES)


def _inside(policy: ToolPolicy, raw: str) -> tuple[Path, str] | Decision:
    """Resolve ``raw`` and return it with its workspace-relative form, or refuse it."""
    if "\x00" in raw:
        return _deny("the path contains a null character")
    root = Path(policy.workspace).resolve()
    path = Path(raw)
    resolved = (path if path.is_absolute() else root / path).resolve()
    if not resolved.is_relative_to(root):
        return _deny("the path is outside this task's workspace")
    relative = resolved.relative_to(root)
    for part in relative.parts:
        # Windows drops trailing dots and spaces, and ':' names a hidden stream.
        if part != part.rstrip(". ") or ":" in part:
            return _deny(f"unusual file name: {part!r}")
        if part.lower() in _PROTECTED_PARTS:
            return _deny(f"{part} is protected configuration")
    return resolved, relative.as_posix()


def _first_secret_under(folder: Path) -> str | None:
    seen = 0
    for current, folders, files in os.walk(folder):
        folders[:] = [name for name in folders if name.lower() not in _NOT_SEARCHED]
        for name in files:
            if is_secret_file(name):
                return (Path(current) / name).relative_to(folder).as_posix()
        seen += len(files)
        if seen > _SEARCH_LIMIT:
            return "(folder too large to check)"
    return None


def decide(policy: ToolPolicy, tool: str, tool_input: Mapping[str, object]) -> Decision:
    if tool in _READ_TOOLS | _WRITE_TOOLS:
        raw = tool_input.get("file_path")
        if not isinstance(raw, str) or not raw:
            return _deny("no file path was given")
        found = _inside(policy, raw)
        if isinstance(found, Decision):
            return found
        resolved, relative = found
        if is_secret_file(resolved.name):
            return _deny(f"{relative} may hold credentials")
        if tool in _WRITE_TOOLS:
            if not policy.writable:
                return _deny("this task is read-only")
            if not path_in_scope(relative, policy.scope):
                allowed = ", ".join(policy.scope)
                return _deny(f"{relative} is outside this task's scope ({allowed})")
            if policy.agent_scope and not path_in_scope(relative, policy.agent_scope):
                allowed = ", ".join(policy.agent_scope)
                return _deny(f"this agent may only change: {allowed}")
        return _allow()

    if tool in _SEARCH_TOOLS:
        raw = tool_input.get("path") or "."
        if not isinstance(raw, str):
            return _deny("the search path is not text")
        found = _inside(policy, raw)
        if isinstance(found, Decision):
            return found
        pattern = tool_input.get("pattern")
        if tool == "Glob" and isinstance(pattern, str):
            normalised = pattern.replace("\\", "/")
            if Path(pattern).anchor or ".." in normalised.split("/") or ":" in pattern:
                return _deny("the pattern must stay inside the search folder")
        if tool == "Grep":
            # Search results quote file contents, so secrets must not be in range.
            target = found[0]
            if target.is_file() and is_secret_file(target.name):
                return _deny(f"{found[1]} may hold credentials")
            if target.is_dir() and (secret := _first_secret_under(target)):
                return _deny(
                    f"that folder holds {secret}, which may contain credentials; "
                    "search a narrower folder or a single file"
                )
        return _allow()

    return _deny(f"the tool {tool!r} is not permitted")
