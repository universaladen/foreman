"""Real processes: environment, program lookup, timeouts, process trees and locks."""

import asyncio
import ctypes
import os
import sys
import time
from contextlib import AbstractContextManager
from pathlib import Path

import pytest

from foreman.domain.errors import ConflictError
from foreman.security.redaction import REDACTED, Redactor
from foreman.tools.environment import ProgramError, child_environment, resolve_program
from foreman.tools.jobs import Job
from foreman.tools.locks import exclusive_lock, first_free_lock
from foreman.tools.process import ProcessResult, ProcessRunner, StreamResult

PYTHON = sys.executable
SECRET = "sk-" + "Qq7" * 14


def run(argv: tuple[str, ...], cwd: Path, timeout: float = 30, limit: int = 65536) -> ProcessResult:
    runner = ProcessRunner(Redactor())
    return asyncio.run(runner.run(argv, cwd=cwd, timeout_seconds=timeout, output_limit=limit))


def alive(pid: int) -> bool:
    kernel = ctypes.WinDLL("kernel32")
    handle = kernel.OpenProcess(0x1000, False, pid)  # query limited information
    if not handle:
        return False
    code = ctypes.c_ulong()
    kernel.GetExitCodeProcess(handle, ctypes.byref(code))
    kernel.CloseHandle(handle)
    return code.value == 259  # STILL_ACTIVE


def spawn_child_script(pid_file: Path, then_sleep: float) -> str:
    return (
        "import subprocess, sys, time, pathlib\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        f"pathlib.Path({str(pid_file)!r}).write_text(str(child.pid))\n"
        "print('started', flush=True)\n"
        f"time.sleep({then_sleep})\n"
    )


def wait_until_dead(pid: int) -> bool:
    deadline = time.monotonic() + 10
    while alive(pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    return not alive(pid)


# Environment


def test_only_allowlisted_variables_pass_through() -> None:
    env = child_environment(
        {
            "Path": "C:\\tools",
            "SystemRoot": "C:\\Windows",
            "OPENAI_API_KEY": SECRET,
            "ANTHROPIC_BASE_URL": "http://127.0.0.1:1",
            "PYTHONPATH": "C:\\x",
            "VIRTUAL_ENV": "C:\\venv",
            "GIT_DIR": "C:\\elsewhere",
        }
    )
    assert set(env) == {"PATH", "SYSTEMROOT"}


def test_relative_and_own_environment_path_entries_are_dropped() -> None:
    entries = ["C:\\tools", ".", "relative\\bin", "\\rooted", "C:\\Own\\Scripts"]
    env = child_environment({"PATH": os.pathsep.join(entries)}, exclude_root=Path("c:\\own"))
    assert env["PATH"] == "C:\\tools"


def test_programs_come_from_path_not_the_working_directory(tmp_path: Path) -> None:
    planted, tools = tmp_path / "project", tmp_path / "tools"
    for folder in (planted, tools):
        folder.mkdir()
        (folder / "helper.cmd").write_text("@echo off\n", encoding="ascii")
    env = {"PATH": str(tools), "PATHEXT": ".EXE;.CMD"}
    found = resolve_program(("helper",), env, planted)
    assert Path(found).parent == tools
    assert Path(resolve_program((".\\helper.cmd",), env, planted)).parent == planted
    with pytest.raises(ProgramError, match="not found"):
        resolve_program(("helper",), {"PATH": ""}, planted)


@pytest.mark.parametrize("argument", ["a&calc", "a|b", "%PATH%", 'say "hi"', "a\nb", "^x", "!x"])
def test_batch_files_refuse_shell_characters(tmp_path: Path, argument: str) -> None:
    (tmp_path / "tool.bat").write_text("@echo off\n", encoding="ascii")
    env = {"PATH": str(tmp_path), "PATHEXT": ".BAT"}
    assert resolve_program(("tool", "plain"), env, tmp_path)
    with pytest.raises(ProgramError, match="batch file"):
        resolve_program(("tool", argument), env, tmp_path)


# Running


def test_exit_code_output_and_directory(tmp_path: Path) -> None:
    script = "import os, sys; print(os.getcwd()); print('oops', file=sys.stderr); sys.exit(3)"
    result = run((PYTHON, "-c", script), tmp_path)
    assert result.exit_code == 3
    assert str(tmp_path) in result.output
    assert "oops" in result.output
    assert not result.timed_out


def test_secrets_are_not_inherited_and_are_redacted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MY_API_KEY", SECRET)
    script = f"import os; print(os.environ.get('MY_API_KEY')); print('{SECRET}')"
    result = run((PYTHON, "-c", script), tmp_path)
    assert result.output.split() == ["None", REDACTED]


def test_long_output_keeps_only_whole_lines_from_the_end(tmp_path: Path) -> None:
    script = "for i in range(5000): print(f'line {i}')"
    result = run((PYTHON, "-c", script), tmp_path, limit=1000)
    lines = result.output.splitlines()
    assert lines[0] == "[earlier output omitted]"
    assert lines[1].startswith("line ")
    assert lines[-1] == "line 4999"
    assert len(result.output) < 1100


def test_one_endless_line_is_dropped_rather_than_cut(tmp_path: Path) -> None:
    result = run((PYTHON, "-c", "print('x' * 5000, end='')"), tmp_path, limit=100)
    assert result.output == "[earlier output omitted]\n"


def test_missing_program_is_a_result_not_a_crash(tmp_path: Path) -> None:
    result = run(("definitely-not-a-program",), tmp_path)
    assert result.exit_code is None
    assert "could not start" in result.output


def test_timeout_kills_the_whole_process_tree(tmp_path: Path) -> None:
    pid_file = tmp_path / "pid"
    result = run((PYTHON, "-c", spawn_child_script(pid_file, 60)), tmp_path, timeout=3)
    assert result.timed_out
    assert result.exit_code is None
    assert "started" in result.output
    assert wait_until_dead(int(pid_file.read_text()))


def test_background_children_do_not_hang_or_survive(tmp_path: Path) -> None:
    pid_file = tmp_path / "pid"
    started = time.monotonic()
    result = run((PYTHON, "-c", spawn_child_script(pid_file, 0)), tmp_path)
    assert result.exit_code == 0
    assert time.monotonic() - started < 20
    assert wait_until_dead(int(pid_file.read_text()))


def test_cancelling_a_run_kills_the_program(tmp_path: Path) -> None:
    pid_file = tmp_path / "pid"

    async def main() -> None:
        runner = ProcessRunner(Redactor())
        job = asyncio.create_task(
            runner.run(
                (PYTHON, "-c", spawn_child_script(pid_file, 60)),
                cwd=tmp_path,
                timeout_seconds=60,
            )
        )
        while not (pid_file.exists() and pid_file.read_text()):
            await asyncio.sleep(0.05)
        job.cancel()
        with pytest.raises(asyncio.CancelledError):
            await job

    asyncio.run(main())
    assert wait_until_dead(int(pid_file.read_text()))


def stream(script: str, cwd: Path, stdin: str = "", **extra: str) -> tuple[list[str], StreamResult]:
    lines: list[str] = []

    async def main() -> StreamResult:
        runner = ProcessRunner(Redactor())
        return await runner.stream(
            (PYTHON, "-c", script), cwd=cwd, stdin=stdin, on_line=lines.append, extra_env=extra
        )

    return lines, asyncio.run(main())


def test_streaming_delivers_lines_input_and_errors(tmp_path: Path) -> None:
    script = (
        "import os, sys; data = sys.stdin.buffer.read().decode('utf-8')\n"
        "sys.stdout.buffer.write(data.upper().encode('utf-8'))\n"
        "print(os.environ['EXTRA_VALUE'], flush=True)\n"
        f"print('{SECRET}', file=sys.stderr); sys.exit(4)\n"
    )
    lines, result = stream(script, tmp_path, "héllo\nworld\n", EXTRA_VALUE="given")
    assert lines == ["HÉLLO", "WORLD", "given"]
    assert result.exit_code == 4
    assert SECRET not in result.errors
    assert REDACTED in result.errors


def test_a_program_may_ignore_a_large_input(tmp_path: Path) -> None:
    _, result = stream("pass", tmp_path, "x" * 5_000_000)
    assert result.exit_code == 0


def test_over_long_lines_are_dropped_not_stored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("foreman.tools.process.MAX_LINE_BYTES", 1000)
    script = "print('a'); print('x' * 300000); print('b', end='')"
    lines, _ = stream(script, tmp_path)
    assert lines == ["a", "b"]


def test_a_failing_listener_stops_the_program_tree(tmp_path: Path) -> None:
    pid_file = tmp_path / "pid"

    def reject(line: str) -> None:
        raise RuntimeError("stop now")

    async def main() -> None:
        runner = ProcessRunner(Redactor())
        await runner.stream(
            (PYTHON, "-c", spawn_child_script(pid_file, 60)),
            cwd=tmp_path,
            stdin="",
            on_line=reject,
        )

    started = time.monotonic()
    with pytest.raises(RuntimeError, match="stop now"):
        asyncio.run(main())
    assert time.monotonic() - started < 30
    assert wait_until_dead(int(pid_file.read_text()))


def test_streaming_a_missing_program(tmp_path: Path) -> None:
    async def main() -> StreamResult:
        runner = ProcessRunner(Redactor())
        return await runner.stream(("no-such-program",), cwd=tmp_path, stdin="", on_line=print)

    result = asyncio.run(main())
    assert result.exit_code is None
    assert "could not start" in result.errors


def test_a_shared_limit_is_released(tmp_path: Path) -> None:
    names = ["slot-0", "slot-1"]

    def take() -> AbstractContextManager[None]:
        return first_free_lock(tmp_path, names, "busy")

    with take(), take(), pytest.raises(ConflictError, match="busy"), take():
        pass
    with first_free_lock(tmp_path, names, "busy"):
        pass
    with pytest.raises(ConflictError, match="inside"), first_free_lock(tmp_path, names, "busy"):
        raise ConflictError("inside")


def test_job_reports_an_unknown_process() -> None:
    job = Job()
    with pytest.raises(OSError, match="OpenProcess"):
        job.add(0)
    job.close()
    job.close()


# Locks


def test_lock_is_exclusive_and_released(tmp_path: Path) -> None:
    with exclusive_lock(tmp_path, "task_1"):
        with pytest.raises(ConflictError, match="right now"), exclusive_lock(tmp_path, "task_1"):
            pass
        with exclusive_lock(tmp_path, "task_2"):
            pass
    with exclusive_lock(tmp_path, "task_1"):
        pass
