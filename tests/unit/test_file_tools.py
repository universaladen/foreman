import subprocess
from pathlib import Path
from typing import Any

import pytest

from foreman.domain.conversation import ToolCall
from foreman.runtime.tools import SPECS, offered, perform
from foreman.security.tool_policy import ToolPolicy
from foreman.tools.files import FileToolError, FileTools


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    root = tmp_path / "work"
    (root / "src").mkdir(parents=True)
    (root / "src" / "a.py").write_bytes(b"one\r\ntwo\r\ntwo\r\n")
    (root / "src" / "b.txt").write_text("needle here\nnothing\n", encoding="utf-8")
    (root / ".git").mkdir()
    (root / ".git" / "config").write_text("needle", encoding="utf-8")
    (root / "binary.bin").write_bytes(b"needle\x00")
    (root / "latin.txt").write_bytes(b"needle \xe9")
    return root


@pytest.fixture
def files(workspace: Path) -> FileTools:
    return FileTools(workspace)


def test_read_returns_quotable_text(files: FileTools) -> None:
    assert files.read("src/a.py") == "src/a.py, lines 1-3 of 3:\none\ntwo\ntwo"
    assert files.read("src/a.py", offset=2, limit=1).endswith("lines 2-2 of 3:\ntwo")
    assert "nothing at line 9" in files.read("src/a.py", offset=9)


def test_long_reads_are_cut(files: FileTools, workspace: Path) -> None:
    (workspace / "long.txt").write_text(("x" * 100 + "\n") * 1000, encoding="utf-8")
    result = files.read("long.txt")
    assert "[cut off" in result
    assert len(result) < 31_000


@pytest.mark.parametrize(
    ("path", "message"),
    [
        ("missing.txt", "no such file"),
        ("binary.bin", "not a text file"),
        ("latin.txt", "UTF-8"),
        ("../outside", "outside the workspace"),
    ],
)
def test_unreadable_files_are_explained(files: FileTools, path: str, message: str) -> None:
    with pytest.raises(FileToolError, match=message):
        files.read(path)


def test_huge_files_are_refused(files: FileTools, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("foreman.tools.files._MAX_FILE_BYTES", 4)
    with pytest.raises(FileToolError, match="too large"):
        files.read("src/a.py")
    with pytest.raises(FileToolError, match="too large"):
        files.write("new.txt", "12345")


def test_edit_keeps_windows_line_endings(files: FileTools, workspace: Path) -> None:
    assert "1 replacement" in files.edit("src/a.py", "one\ntwo", "ONE\ntwo")
    assert (workspace / "src" / "a.py").read_bytes() == b"ONE\r\ntwo\r\ntwo\r\n"
    assert "2 replacement" in files.edit("src/a.py", "two", "2", replace_all=True)
    assert (workspace / "src" / "a.py").read_bytes() == b"ONE\r\n2\r\n2\r\n"


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("", "x", "must not be empty"),
        ("one", "one", "the same"),
        ("zzz", "x", "not found"),
        ("two", "x", "appears 2 times"),
    ],
)
def test_ambiguous_edits_change_nothing(
    files: FileTools, workspace: Path, old: str, new: str, message: str
) -> None:
    with pytest.raises(FileToolError, match=message):
        files.edit("src/a.py", old, new)
    assert (workspace / "src" / "a.py").read_bytes() == b"one\r\ntwo\r\ntwo\r\n"


def test_write_creates_folders_and_keeps_line_style(files: FileTools, workspace: Path) -> None:
    assert files.write("deep/er/new.txt", "a\nb\n") == "Created deep/er/new.txt."
    assert (workspace / "deep" / "er" / "new.txt").read_bytes() == b"a\nb\n"
    assert files.write("src/a.py", "x\ny\r\n") == "Replaced src/a.py."
    assert (workspace / "src" / "a.py").read_bytes() == b"x\r\ny\r\n"
    with pytest.raises(FileToolError, match="folder"):
        files.write("src", "x")


def test_search_skips_git_binaries_secrets_and_links(
    files: FileTools, workspace: Path, tmp_path: Path
) -> None:
    outside = tmp_path / "private"
    outside.mkdir()
    (outside / "o.txt").write_text("needle outside", encoding="utf-8")
    subprocess.run(  # noqa: S603
        ["cmd", "/c", "mklink", "/J", str(workspace / "link"), str(outside)],  # noqa: S607
        check=True,
        capture_output=True,
    )
    (workspace / ".env").write_text("needle=secret", encoding="utf-8")
    assert files.grep("needle") == "src/b.txt:1: needle here"
    assert files.grep("needle", "src/b.txt") == "src/b.txt:1: needle here"
    assert files.grep("absent") == "No matches."
    listed = files.glob("**/*")
    assert "o.txt" not in listed and ".git" not in listed
    assert files.glob("*.txt", "src") == "src/b.txt"
    assert files.glob("*.none") == "No files match."


def test_search_text_is_literal(files: FileTools, workspace: Path) -> None:
    (workspace / "r.txt").write_text("a.c\nabc\n", encoding="utf-8")
    assert files.grep("a.c", "r.txt") == "r.txt:1: a.c"


def test_search_results_are_limited(
    files: FileTools, workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("foreman.tools.files._MAX_MATCHES", 1)
    monkeypatch.setattr("foreman.tools.files._MAX_FOUND", 1)
    assert "more matches" in files.grep("two")
    assert "more files" in files.glob("src/*")


@pytest.mark.parametrize(("pattern", "path"), [("", "."), ("x", "nowhere")])
def test_bad_searches_are_explained(files: FileTools, pattern: str, path: str) -> None:
    with pytest.raises(FileToolError):
        files.grep(pattern, path)


def test_an_unusable_pattern_is_explained(files: FileTools) -> None:
    with pytest.raises(FileToolError, match="unusable pattern"):
        files.glob("")


# The checks in front of the operations


def run(workspace: Path, name: str, writable: bool = True, **arguments: Any) -> tuple[str, bool]:
    policy = ToolPolicy(workspace=str(workspace), writable=writable, scope=("src/",))
    done = perform(ToolCall(id="c", name=name, arguments=arguments), policy, FileTools(workspace))
    assert done.result.call_id == "c"
    return done.result.content, done.refused


def test_allowed_calls_run(workspace: Path) -> None:
    content, refused = run(workspace, "Read", file_path="src/b.txt")
    assert "needle here" in content and not refused


@pytest.mark.parametrize(
    ("name", "arguments", "expected"),
    [
        ("Write", {"file_path": "other.txt", "content": "x"}, "outside this task's scope"),
        ("Read", {"file_path": "../x"}, "outside"),
        ("Bash", {"command": "dir"}, "there is no tool 'Bash'"),
    ],
)
def test_forbidden_calls_are_refused(
    workspace: Path, name: str, arguments: dict[str, Any], expected: str
) -> None:
    content, refused = run(workspace, name, **arguments)
    assert refused and content.startswith("Refused") and expected in content
    assert not (workspace / "other.txt").exists()


def test_readers_are_not_offered_writing_tools(workspace: Path) -> None:
    assert {s.name for s in offered(False)} == {"Read", "Glob", "Grep"}
    assert {s.name for s in offered(True)} == set(SPECS)
    content, refused = run(workspace, "Write", writable=False, file_path="src/n", content="x")
    assert refused and "there is no tool" in content


@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        ({}, "missing argument: file_path"),
        ({"file_path": 3}, "file_path must be a string"),
        ({"file_path": "a", "offset": True}, "offset must be a integer"),
        ({"file_path": "a", "mode": "x"}, "unknown argument: mode"),
        ({"file_path": "src/nope"}, "no such file"),
    ],
)
def test_mistakes_are_explained_to_the_model(
    workspace: Path, arguments: dict[str, Any], expected: str
) -> None:
    content, refused = run(workspace, "Read", **arguments)
    assert not refused and expected in content


def test_unreadable_arguments_and_system_errors_do_not_escape(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    policy = ToolPolicy(workspace=str(workspace), writable=True, scope=("src/",))
    broken = ToolCall(id="c", name="Read", problem="the arguments were not valid JSON")
    assert "not valid JSON" in perform(broken, policy, FileTools(workspace)).result.content

    def fail(self: FileTools, file_path: str) -> str:
        raise PermissionError("locked")

    monkeypatch.setattr(FileTools, "read", fail)
    content, _ = run(workspace, "Read", file_path="src/a.py")
    assert content == "Error: the operation failed (PermissionError)."
