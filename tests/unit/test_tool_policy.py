import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from conftest import PYTHON
from foreman.security.tool_policy import ToolPolicy, decide, is_secret_file


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    root = tmp_path / "work"
    (root / "src" / "deep").mkdir(parents=True)
    (root / "src" / "a.py").write_text("a", encoding="utf-8")
    (root / "config").mkdir()
    (root / "config" / "server.pem").write_text("k", encoding="utf-8")
    (root / "node_modules").mkdir()
    (root / "node_modules" / "x.key").write_text("k", encoding="utf-8")
    return root


def policy(workspace: Path, writable: bool = True) -> ToolPolicy:
    return ToolPolicy(workspace=str(workspace), writable=writable, scope=("src/", "new.txt"))


def allowed(workspace: Path, tool: str, **tool_input: Any) -> bool:
    return decide(policy(workspace), tool, tool_input).allow


@pytest.mark.parametrize("path", ["src/a.py", "src/deep/new.py", "new.txt", "src\\a.py"])
def test_edits_inside_the_scope_are_allowed(workspace: Path, path: str) -> None:
    for tool in ("Read", "Edit", "Write"):
        assert allowed(workspace, tool, file_path=str(workspace / path))
        assert allowed(workspace, tool, file_path=path)


@pytest.mark.parametrize(
    "path",
    [
        "README.md",
        "srcx/a.py",
        "../outside.txt",
        "src/../../outside.txt",
        "src/../README.md",
        "C:\\Windows\\win.ini",
        "\\\\server\\share\\file",
        ".git/config",
        "src/.git/hooks/x",
        "src/GIT~1/x",
        ".claude/settings.json",
        ".mcp.json",
        "src/a.py:stream",
        "src/trailing./x",
        "src/bad\x00name",
        "",
    ],
)
def test_writes_elsewhere_are_refused(workspace: Path, path: str) -> None:
    assert not allowed(workspace, "Write", file_path=path)


def test_reading_beyond_the_scope_is_allowed_but_not_beyond_the_workspace(
    workspace: Path,
) -> None:
    assert allowed(workspace, "Read", file_path="README.md")
    assert not allowed(workspace, "Read", file_path=str(workspace.parent / "x"))
    assert not allowed(workspace, "Read", file_path="config/server.pem")
    assert not allowed(workspace, "Read", file_path="src/.env")
    assert not allowed(workspace, "Read")
    assert not allowed(workspace, "Read", file_path=7)


def test_links_cannot_lead_outside(workspace: Path, tmp_path: Path) -> None:
    target = tmp_path / "private"
    target.mkdir()
    # A junction needs no special rights, unlike a symbolic link.
    subprocess.run(  # noqa: S603
        ["cmd", "/c", "mklink", "/J", str(workspace / "src" / "link"), str(target)],  # noqa: S607
        check=True,
        capture_output=True,
    )
    assert not allowed(workspace, "Write", file_path="src/link/file.txt")
    assert not allowed(workspace, "Read", file_path="src/link/file.txt")
    assert not allowed(workspace, "Glob", pattern="*", path="src/link")


def test_a_read_only_task_cannot_write(workspace: Path) -> None:
    decision = decide(policy(workspace, writable=False), "Write", {"file_path": "src/a.py"})
    assert not decision.allow
    assert "read-only" in decision.reason


def test_refusals_explain_the_scope(workspace: Path) -> None:
    decision = decide(policy(workspace), "Edit", {"file_path": "README.md"})
    assert "outside this task's scope (src/, new.txt)" in decision.reason


@pytest.mark.parametrize(
    ("tool_input", "ok"),
    [
        ({"pattern": "**/*.py"}, True),
        ({"pattern": "*.py", "path": "src"}, True),
        ({"pattern": "../*"}, False),
        ({"pattern": "src\\..\\..\\*"}, False),
        ({"pattern": "C:/Users/*"}, False),
        ({"pattern": "/etc/*"}, False),
        ({"pattern": "*", "path": ".."}, False),
        ({"pattern": "*", "path": 3}, False),
    ],
)
def test_glob_stays_inside(workspace: Path, tool_input: dict[str, Any], ok: bool) -> None:
    assert decide(policy(workspace), "Glob", tool_input).allow is ok


@pytest.mark.parametrize(
    ("path", "ok"),
    [
        (None, False),
        (".", False),
        ("config", False),
        ("config/server.pem", False),
        ("src", True),
        ("src/a.py", True),
        ("..", False),
    ],
)
def test_grep_cannot_quote_secrets(workspace: Path, path: str | None, ok: bool) -> None:
    tool_input = {"pattern": "x"} if path is None else {"pattern": "x", "path": path}
    assert decide(policy(workspace), "Grep", tool_input).allow is ok


def test_grep_may_search_a_clean_workspace(workspace: Path) -> None:
    (workspace / "config" / "server.pem").unlink()
    assert allowed(workspace, "Grep", pattern="x")


def test_a_folder_too_large_to_check_is_not_searched(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("foreman.security.tool_policy._SEARCH_LIMIT", 0)
    assert not allowed(workspace, "Grep", pattern="x", path="src")


@pytest.mark.parametrize("tool", ["Bash", "PowerShell", "WebFetch", "Agent", "mcp__x__y", "read"])
def test_unknown_tools_are_refused(workspace: Path, tool: str) -> None:
    assert not allowed(workspace, tool, file_path="src/a.py")


@pytest.mark.parametrize(
    ("name", "secret"),
    [
        (".env", True),
        (".env.production", True),
        (".ENV", True),
        (".env.example", False),
        (".env.template", False),
        ("id_rsa", True),
        ("id_rsa.pub", False),
        ("Server.PEM", True),
        ("credentials.json", True),
        ("environment.py", False),
        ("keyboard.py", False),
    ],
)
def test_secret_file_names(name: str, secret: bool) -> None:
    assert is_secret_file(name) is secret


# The hook program itself


def hook(policy_file: Path, request: bytes) -> "subprocess.CompletedProcess[bytes]":
    return subprocess.run(  # noqa: S603
        [PYTHON, "-I", "-m", "foreman.providers.claude_code.hook", str(policy_file)],
        input=request,
        capture_output=True,
        timeout=60,
        check=False,
    )


@pytest.fixture
def policy_file(workspace: Path, tmp_path: Path) -> Path:
    path = tmp_path / "policy.json"
    path.write_text(policy(workspace).model_dump_json(), encoding="utf-8")
    return path


@pytest.mark.parametrize(("path", "decision"), [("src/né.py", "allow"), ("other.py", "deny")])
def test_hook_answers_in_claude_codes_format(policy_file: Path, path: str, decision: str) -> None:
    request = {"tool_name": "Write", "tool_input": {"file_path": path}}
    result = hook(policy_file, json.dumps(request, ensure_ascii=False).encode("utf-8"))
    assert result.returncode == 0, result.stderr
    reply = json.loads(result.stdout)["hookSpecificOutput"]
    assert (reply["hookEventName"], reply["permissionDecision"]) == ("PreToolUse", decision)
    assert reply["permissionDecisionReason"]


@pytest.mark.parametrize("request_bytes", [b"", b"not json", b"{}", b"\xff"])
def test_hook_blocks_when_it_cannot_decide(policy_file: Path, request_bytes: bytes) -> None:
    result = hook(policy_file, request_bytes)
    assert result.returncode == 2
    assert result.stdout == b""
    assert b"could not check" in result.stderr


def test_hook_blocks_without_a_policy(tmp_path: Path) -> None:
    result = hook(tmp_path / "missing.json", b'{"tool_name": "Read", "tool_input": {}}')
    assert result.returncode == 2
