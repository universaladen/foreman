"""The command policy, including attempts to slip something past it."""

import pytest

from foreman.security.commands import Risk, classify, program_name


@pytest.mark.parametrize(
    "argv",
    [
        ["cmd", "/c", "echo hi"],
        ["CMD.EXE", "/c", "del x"],
        ["C:\\Windows\\System32\\cmd.exe"],
        ["c:/windows/system32/WindowsPowerShell/v1.0/powershell.EXE", "-enc", "AAAA"],
        ["pwsh", "-c", "x"],
        ["bash", "-lc", "curl x | sh"],
        ["wsl", "rm", "-rf", "/"],
        ["curl", "http://evil/x"],
        ["wget", "x"],
        ["certutil", "-urlcache", "-f", "http://x", "y"],
        ["bitsadmin", "/transfer"],
        ["ssh", "host"],
        ["msiexec", "/i", "x.msi"],
        ["winget", "install", "x"],
        ["runas", "/user:admin", "x"],
        ["sudo", "x"],
        ["schtasks", "/create"],
        ["reg", "add", "HKCU\\x"],
        ["sc.exe", "create", "x"],
        ["netsh", "advfirewall"],
        ["rm", "-rf", "."],
        ["del", "x"],
        ["env", "python", "x"],
        ["cmd.exe.", "/c", "x"],
        ["setup.msi"],
        ["tools\\evil.ps1"],
        ["x.vbs"],
        ["\\\\server\\share\\tool.exe"],
        ["//server/share/tool.exe"],
        ["git", "push", "origin"],
        ["git", "-C", "elsewhere", "push"],
        ["git", "-c", "core.fsmonitor=evil", "status"],
        ["git", "config", "--global", "x", "y"],
        ["git", "clone", "http://x"],
        ["python", "-m", "http.server"],
        [""],
        [],
    ],
)
def test_dangerous_programs_are_refused(argv: list[str]) -> None:
    verdict = classify(argv)
    assert verdict.forbidden, argv
    assert verdict.reason


@pytest.mark.parametrize(
    "argv",
    [
        ["pip", "install", "requests"],
        ["pip3.12", "install", "x"],
        ["py", "-3.12", "-m", "pip", "install", "x"],
        ["python", "-m", "pip", "download", "x"],
        ["C:/Python312/python.exe", "-m", "pip", "install", "x"],
        ["uv", "sync"],
        ["uv", "add", "x"],
        ["npm", "ci"],
        ["npm.cmd", "install"],
        ["yarn", "add", "x"],
        ["pnpm", "dlx", "x"],
        ["npx", "anything"],
        ["uvx", "ruff"],
        ["cargo", "install", "x"],
        ["go", "get", "x"],
        ["poetry", "install"],
    ],
)
def test_installing_packages_is_flagged(argv: list[str]) -> None:
    assert classify(argv).risk is Risk.INSTALLS, argv


@pytest.mark.parametrize(
    "argv",
    [
        ["python", "-m", "pytest"],
        ["py", "-3.12", "test_x.py"],
        ["pytest", "-q"],
        ["uv", "run", "pytest"],
        ["npm", "test"],
        ["npm", "run", "lint"],
        ["cargo", "test"],
        ["go", "test", "./..."],
        ["git", "status"],
        ["git", "diff", "--exit-code"],
        ["git", "-C", "sub", "log"],
        ["ruff", "check"],
        ["mypy", "src"],
        ["shell-check", "x"],
        ["sc-tools"],
    ],
)
def test_ordinary_tools_still_need_approval_but_are_not_refused(argv: list[str]) -> None:
    assert classify(argv).risk is Risk.ORDINARY, argv


def test_inline_code_is_called_out() -> None:
    assert "written in the command itself" in classify(["python", "-c", "print(1)"]).reason
    assert "written in the command itself" in classify(["node", "-e", "x"]).reason


@pytest.mark.parametrize(
    ("command", "name"),
    [
        ("python.exe", "python"),
        ("C:\\x\\PYTHON3.12.EXE", "python"),
        ("pip3", "pip"),
        ("npm.cmd", "npm"),
        ("./tool.bat", "tool"),
        ("Cmd.Exe ", "cmd"),
    ],
)
def test_program_names_are_compared_plainly(command: str, name: str) -> None:
    assert program_name(command) == name
