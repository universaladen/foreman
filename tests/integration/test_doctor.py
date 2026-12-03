"""``foreman doctor`` and the pieces that differ in a standalone build."""

import sys
from pathlib import Path

import pytest

from foreman.cli.main import main
from foreman.config.paths import AppPaths
from foreman.domain.errors import ConfigError
from foreman.service.doctor import Level
from foreman.tools import frozen
from foreman.tools.process import ProcessResult


@pytest.fixture(autouse=True)
def home(paths: AppPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FOREMAN_HOME", str(paths.root))


def test_it_reports_what_is_here(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["doctor"]) == 0
    out = capsys.readouterr().out
    assert "Git" in out and "Windows" in out and "Foreman can run here" in out
    assert "Python package" in out and "Desktop app" in out


def test_without_git_it_says_something_required_is_missing(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def nothing(self: object, argv: tuple[str, ...], **_: object) -> ProcessResult:
        return ProcessResult(None, "could not start")

    monkeypatch.setattr("foreman.tools.process.ProcessRunner.run", nothing)
    assert main(["doctor"]) == 1
    out = capsys.readouterr().out
    assert "missing" in out and "install Git for Windows" in out
    assert "Claude Code" in out and "optional" in out


def test_an_old_git_a_broken_key_store_and_elevation_are_warnings(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def old(self: object, argv: tuple[str, ...], **_: object) -> ProcessResult:
        return ProcessResult(0, "git version 2.20.1.windows.1")

    def broken(self: object, name: str) -> None:
        raise ConfigError("cannot read Credential Manager")

    monkeypatch.setattr("foreman.tools.process.ProcessRunner.run", old)
    monkeypatch.setattr("foreman.security.credentials.SecretStore.get", broken)
    monkeypatch.setattr("foreman.service.doctor.privileges.is_elevated", lambda: True)
    main(["doctor"])
    out = capsys.readouterr().out
    assert "developed with 2.39" in out and "cannot be read: ConfigError" in out
    assert "running elevated" in out
    assert Level.WARNING.value in out


def test_the_claude_hook_command_depends_on_how_foreman_runs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    program, arguments = frozen.hook_command(tmp_path / "policy.json")
    assert program == sys.executable and arguments[:3] == [
        "-I",
        "-m",
        "foreman.providers.claude_code.hook",
    ]
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "foreman-desktop.exe"))
    program, arguments = frozen.hook_command(tmp_path / "policy.json")
    assert program == str(tmp_path / "foreman.exe")
    assert arguments == [frozen.HOOK_FLAG, str(tmp_path / "policy.json")]


def test_restoring_the_dll_search_only_matters_when_frozen(monkeypatch: pytest.MonkeyPatch) -> None:
    frozen.restore_dll_search()  # nothing to do from a package
    called: list[object] = []

    class Kernel:
        def SetDllDirectoryW(self, value: object) -> None:  # noqa: N802 - Windows' name
            called.append(value)

    class Library:
        kernel32 = Kernel()

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr("foreman.tools.frozen.ctypes.windll", Library())
    frozen.restore_dll_search()
    assert called == [None]
