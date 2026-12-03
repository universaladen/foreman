import asyncio
import json
import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from foreman.config.paths import AppPaths
from foreman.config.settings import LoggingSettings, LogLevel
from foreman.observability.logging import (
    LOG_FILE_NAME,
    LoggingSession,
    configure_logging,
    log_context,
)
from foreman.security.redaction import REDACTED, Redactor

SECRET = "sk-" + "Zz9" * 14

log = logging.getLogger("foreman.test")


@pytest.fixture
def paths(tmp_path: Path) -> AppPaths:
    return AppPaths(tmp_path)


@pytest.fixture
def session(paths: AppPaths) -> Iterator[LoggingSession]:
    active = configure_logging(paths, LoggingSettings(console=False), Redactor())
    yield active
    active.close()


def entries(paths: AppPaths) -> list[dict[str, Any]]:
    text = (paths.logs / LOG_FILE_NAME).read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines()]


@pytest.mark.usefixtures("session")
def test_records_are_json_lines_with_extra_data(paths: AppPaths) -> None:
    log.info("task %s started", "task_1", extra={"attempt": 2, "api_key": "opaque"})
    (entry,) = entries(paths)
    assert entry["message"] == "task task_1 started"
    assert entry["level"] == "INFO"
    assert entry["logger"] == "foreman.test"
    assert entry["time"].endswith("+00:00")
    assert entry["data"] == {"attempt": 2, "api_key": REDACTED}


@pytest.mark.usefixtures("session")
def test_secrets_never_reach_the_file(paths: AppPaths) -> None:
    log.info("using %s", SECRET)
    log.info("details", extra={"nested": {"list": [SECRET]}})
    try:
        raise RuntimeError(f"rejected key {SECRET}")
    except RuntimeError:
        log.exception("call failed")
    log.warning("with stack %s", SECRET, stack_info=True)
    logging.getLogger("some.library").error("GET https://u:%s@host/", "hunter2pass")

    text = (paths.logs / LOG_FILE_NAME).read_text(encoding="utf-8")
    assert SECRET not in text
    assert "hunter2pass" not in text
    recorded = entries(paths)
    assert len(recorded) == 5
    assert "RuntimeError" in recorded[2]["exception"]
    assert "Stack (most recent call last)" in recorded[3]["exception"]


def test_console_output_is_redacted(paths: AppPaths, capsys: pytest.CaptureFixture[str]) -> None:
    active = configure_logging(paths, LoggingSettings(), Redactor())
    try:
        try:
            raise ValueError(SECRET)
        except ValueError:
            log.exception("bad %s", SECRET)
    finally:
        active.close()
    shown = capsys.readouterr().err
    assert "ERROR" in shown
    assert "ValueError" in shown
    assert SECRET not in shown


@pytest.mark.usefixtures("session")
def test_broken_format_arguments_are_not_printed_raw(
    paths: AppPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    # pytest installs its own handler on the root logger; keep this record away from it.
    handlers = [h for h in logging.getLogger().handlers if type(h).__module__ != "_pytest.logging"]
    record = logging.makeLogRecord({"msg": "count %d", "args": (SECRET,), "levelno": logging.INFO})
    for handler in handlers:
        handler.handle(record)
    (entry,) = entries(paths)
    assert entry["message"].startswith("<unformattable log message")
    assert SECRET not in capsys.readouterr().err


def test_failed_write_does_not_echo_the_record(
    paths: AppPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = logging.getLogger()
    before = list(root.handlers)
    active = configure_logging(paths, LoggingSettings(console=False), Redactor())
    try:
        (handler,) = [h for h in root.handlers if h not in before]

        def disk_full(record: logging.LogRecord) -> bool:
            raise OSError("disk full")

        # Fails inside the handler's write path, as a full or locked disk would.
        monkeypatch.setattr(handler, "shouldRollover", disk_full)
        handler.handle(
            logging.makeLogRecord({"msg": "key %s", "args": (SECRET,), "levelno": logging.INFO})
        )
    finally:
        active.close()
    shown = capsys.readouterr().err
    assert "could not write a log record (OSError)" in shown
    assert SECRET not in shown


@pytest.mark.usefixtures("session")
def test_unpaired_surrogates_do_not_drop_a_record(paths: AppPaths) -> None:
    log.info("process said \udcff")
    assert len(entries(paths)) == 1


@pytest.mark.usefixtures("session")
def test_context_is_nested_and_restored(paths: AppPaths) -> None:
    with log_context(project_id="proj_1"):
        with log_context(task_id="task_1", run_id="run_1"):
            log.info("inner")
        log.info("outer")
    log.info("none")
    inner, outer, none = entries(paths)
    assert (inner["project_id"], inner["task_id"], inner["run_id"]) == (
        "proj_1",
        "task_1",
        "run_1",
    )
    assert outer["project_id"] == "proj_1"
    assert "task_id" not in outer
    assert "project_id" not in none


@pytest.mark.usefixtures("session")
def test_concurrent_tasks_keep_their_own_context(paths: AppPaths) -> None:
    async def work(task_id: str) -> None:
        with log_context(task_id=task_id):
            await asyncio.sleep(0)
            log.info(task_id)

    async def main() -> None:
        await asyncio.gather(work("task_a"), work("task_b"))

    asyncio.run(main())
    ours = [entry for entry in entries(paths) if entry["logger"] == "foreman.test"]
    assert len(ours) == 2
    assert all(entry["message"] == entry["task_id"] for entry in ours)


def test_level_is_applied_and_restored_on_close(paths: AppPaths) -> None:
    root = logging.getLogger()
    before_level, before_handlers = root.level, list(root.handlers)
    active = configure_logging(
        paths, LoggingSettings(level=LogLevel.ERROR, console=False), Redactor()
    )
    log.warning("hidden")
    log.error("shown")
    active.close()
    active.close()
    assert [entry["message"] for entry in entries(paths)] == ["shown"]
    assert root.level == before_level
    assert root.handlers == before_handlers


def test_log_file_rotates(paths: AppPaths) -> None:
    active = configure_logging(
        paths, LoggingSettings(max_file_mb=1, backup_count=1, console=False), Redactor()
    )
    try:
        for _ in range(3):
            log.info("x" * 600_000)
    finally:
        active.close()
    assert sorted(path.name for path in paths.logs.iterdir()) == [
        LOG_FILE_NAME,
        f"{LOG_FILE_NAME}.1",
    ]
