"""Run a command without a shell, with a timeout and bounded, redacted output.

This limits accidents. It is not a sandbox: the program runs with the user's
own rights.
"""

import asyncio
import logging
import subprocess
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

from foreman.security.redaction import Redactor
from foreman.tools.environment import ProgramError, child_environment, resolve_program
from foreman.tools.jobs import Job

log = logging.getLogger(__name__)

DEFAULT_OUTPUT_LIMIT = 64 * 1024
MAX_LINE_BYTES = 8 * 1024 * 1024
_DRAIN_SECONDS = 5.0
_POLL_SECONDS = 0.02


@dataclass(frozen=True)
class StreamResult:
    exit_code: int | None
    """``None`` if the program did not start."""
    errors: str
    """The end of standard error, redacted."""


@dataclass(frozen=True)
class ProcessResult:
    exit_code: int | None
    """``None`` if the program did not start or was killed for taking too long."""
    output: str
    """Combined stdout and stderr: the end of it, if there was too much."""
    timed_out: bool = False


class _Tail:
    def __init__(self, limit: int) -> None:
        self._limit = limit
        self._data = bytearray()
        self._dropped = False

    def add(self, chunk: bytes) -> None:
        self._data += chunk
        if len(self._data) > self._limit:
            del self._data[: -self._limit]
            self._dropped = True

    def text(self) -> str:
        data = bytes(self._data)
        if self._dropped:
            # Start at a whole line so a secret cut in half cannot slip past redaction.
            data = data[data.find(b"\n") + 1 :] if b"\n" in data else b""
        text = data.decode("utf-8", errors="replace").replace("\r\n", "\n")
        return f"[earlier output omitted]\n{text}" if self._dropped else text


async def _collect(stream: asyncio.StreamReader, tail: _Tail) -> None:
    while chunk := await stream.read(8192):
        tail.add(chunk)


async def _lines(stream: asyncio.StreamReader, on_line: Callable[[str], None]) -> None:
    """Deliver whole lines. Over-long ones are dropped rather than held in memory."""
    pending = bytearray()
    oversized = False
    while chunk := await stream.read(65536):
        *complete, rest = chunk.split(b"\n")
        for piece in complete:
            if not oversized:
                pending += piece
                on_line(pending.decode("utf-8", errors="replace").rstrip("\r"))
            pending.clear()
            oversized = False
        if not oversized:
            pending += rest
            if len(pending) > MAX_LINE_BYTES:
                log.warning("dropping an output line longer than %d bytes", MAX_LINE_BYTES)
                pending.clear()
                oversized = True
    if pending:
        on_line(pending.decode("utf-8", errors="replace").rstrip("\r"))


async def _feed(stream: asyncio.StreamWriter, data: bytes) -> None:
    # The program may exit without reading everything.
    with suppress(BrokenPipeError, ConnectionResetError):
        stream.write(data)
        await stream.drain()
        stream.close()
        await stream.wait_closed()


def _confine(process: asyncio.subprocess.Process) -> Job | None:
    job: Job | None = None
    try:
        job = Job()
        job.add(process.pid)
    except OSError:
        # A command that already exited cannot be added; that is harmless.
        if process.returncode is None:
            log.warning("could not confine a process tree", exc_info=True)
    return job


async def _exited(process: asyncio.subprocess.Process, timeout_seconds: float | None) -> bool:
    """Wait for the exit code. Returns ``False`` if the time ran out first.

    Waiting on the pipes too would block for as long as any background child
    keeps them open.
    """
    loop = asyncio.get_running_loop()
    deadline = None if timeout_seconds is None else loop.time() + timeout_seconds
    while process.returncode is None:
        if deadline is not None and loop.time() >= deadline:
            return False
        await asyncio.sleep(_POLL_SECONDS)
    return True


async def _stop(
    process: asyncio.subprocess.Process, job: Job | None, readers: list["asyncio.Task[None]"]
) -> None:
    """End the process tree and finish reading its output."""
    if job is not None:
        job.close()
    if process.returncode is None:
        with suppress(ProcessLookupError):
            process.kill()
    _, unfinished = await asyncio.wait(readers, timeout=_DRAIN_SECONDS)
    for reader in unfinished:
        log.warning("gave up reading output from a finished process")
        reader.cancel()
    await asyncio.gather(*readers, return_exceptions=True)
    await process.wait()


class ProcessRunner:
    def __init__(self, redactor: Redactor, environ: Mapping[str, str] | None = None) -> None:
        self._redactor = redactor
        self._environ = environ

    async def run(
        self,
        argv: tuple[str, ...],
        *,
        cwd: Path,
        timeout_seconds: float,
        output_limit: int = DEFAULT_OUTPUT_LIMIT,
    ) -> ProcessResult:
        env = child_environment(self._environ)
        try:
            program = resolve_program(argv, env, cwd)
            process = await asyncio.create_subprocess_exec(
                program,
                *argv[1:],
                cwd=cwd,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        except (ProgramError, OSError, ValueError) as error:
            return ProcessResult(None, self._redactor.redact_text(f"could not start: {error}"))

        tail = _Tail(output_limit)
        assert process.stdout is not None  # noqa: S101 - guaranteed by stdout=PIPE
        reader = asyncio.create_task(_collect(process.stdout, tail))
        job = _confine(process)
        try:
            finished = await _exited(process, timeout_seconds)
        finally:
            await _stop(process, job, [reader])

        output = self._redactor.redact_text(tail.text())
        if not finished:
            output = f"{output}\n[stopped after {timeout_seconds:g} seconds]"
            return ProcessResult(None, output, timed_out=True)
        return ProcessResult(process.returncode, output)

    async def stream(
        self,
        argv: tuple[str, ...],
        *,
        cwd: Path,
        stdin: str,
        on_line: Callable[[str], None],
        extra_env: Mapping[str, str] | None = None,
    ) -> StreamResult:
        """Run a long-lived program, handing each line of standard output to ``on_line``.

        Lines arrive unredacted so they can be interpreted; redact before storing
        them. There is no time limit: cancel the call to stop the process tree. An
        exception from ``on_line`` stops it too, and is raised here.
        """
        env = child_environment(self._environ) | dict(extra_env or {})
        try:
            program = resolve_program(argv, env, cwd)
            process = await asyncio.create_subprocess_exec(
                program,
                *argv[1:],
                cwd=cwd,
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        except (ProgramError, OSError, ValueError) as error:
            message = self._redactor.redact_text(f"could not start: {error}")
            return StreamResult(None, message)

        assert process.stdin and process.stdout and process.stderr  # noqa: S101 - all piped
        errors = _Tail(DEFAULT_OUTPUT_LIMIT)
        output = asyncio.create_task(_lines(process.stdout, on_line))
        readers = [output, asyncio.create_task(_collect(process.stderr, errors))]
        job = _confine(process)
        feeder = asyncio.create_task(_feed(process.stdin, stdin.encode("utf-8")))
        try:
            while process.returncode is None:
                if output.done() and (problem := output.exception()):
                    raise problem
                await asyncio.sleep(_POLL_SECONDS)
        finally:
            feeder.cancel()
            await asyncio.gather(feeder, return_exceptions=True)
            await _stop(process, job, readers)
        if not output.cancelled() and (problem := output.exception()):
            raise problem
        return StreamResult(process.returncode, self._redactor.redact_text(errors.text()))
