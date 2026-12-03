"""Structured, redacted logging.

Handlers are attached to the root logger so that messages from third-party
libraries pass through the same redaction as Foreman's own.
"""

import json
import logging
import sys
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from types import MappingProxyType
from typing import TextIO

from foreman.config.paths import AppPaths
from foreman.config.settings import LoggingSettings
from foreman.security.redaction import Redactor

LOG_FILE_NAME = "foreman.jsonl"

_context: ContextVar[MappingProxyType[str, str]] = ContextVar(
    "foreman_log_context", default=MappingProxyType({})
)

# Attributes every LogRecord has; anything else was passed through ``extra``.
_STANDARD_ATTRIBUTES = frozenset(vars(logging.makeLogRecord({}))) | {"message", "asctime"}


@contextmanager
def log_context(
    *,
    project_id: str | None = None,
    task_id: str | None = None,
    run_id: str | None = None,
) -> Iterator[None]:
    """Tag every record logged inside this block. Safe across asyncio tasks."""
    added = {"project_id": project_id, "task_id": task_id, "run_id": run_id}
    merged = {**_context.get(), **{key: value for key, value in added.items() if value}}
    token = _context.set(MappingProxyType(merged))
    try:
        yield
    finally:
        _context.reset(token)


class _RedactingFormatter(logging.Formatter):
    def __init__(self, redactor: Redactor) -> None:
        super().__init__()
        self._redactor = redactor

    def _message(self, record: logging.LogRecord) -> str:
        try:
            message = record.getMessage()
        except Exception:
            # The default handling would print the raw arguments to stderr.
            message = f"<unformattable log message from {record.pathname}:{record.lineno}>"
        return self._redactor.redact_text(message)

    def _exception(self, record: logging.LogRecord) -> str | None:
        parts = []
        if record.exc_info:
            parts.append(self.formatException(record.exc_info))
        if record.stack_info:
            parts.append(self.formatStack(record.stack_info))
        return self._redactor.redact_text("\n".join(parts)) if parts else None


class JsonFormatter(_RedactingFormatter):
    """One JSON object per line."""

    def format(self, record: logging.LogRecord) -> str:
        extra = {
            key: value for key, value in vars(record).items() if key not in _STANDARD_ATTRIBUTES
        }
        entry: dict[str, object] = {
            "time": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": self._message(record),
            **_context.get(),
        }
        if extra:
            entry["data"] = self._redactor.redact_value(extra)
        if exception := self._exception(record):
            entry["exception"] = exception
        return json.dumps(entry, ensure_ascii=False)


class ConsoleFormatter(_RedactingFormatter):
    def format(self, record: logging.LogRecord) -> str:
        time = datetime.fromtimestamp(record.created, UTC).astimezone().strftime("%H:%M:%S")
        line = f"{time} {record.levelname:<7} {record.name}: {self._message(record)}"
        if exception := self._exception(record):
            line = f"{line}\n{exception}"
        return line


class _SafeErrors(logging.Handler):
    """Report a failed write without echoing the record.

    The standard handler prints the raw message and arguments to stderr when a
    write fails (disk full, log file locked), which would bypass redaction.
    """

    def handleError(self, record: logging.LogRecord) -> None:  # noqa: N802 - stdlib name
        if sys.stderr is None:
            return
        error = sys.exc_info()[0]
        reason = error.__name__ if error else "unknown error"
        # Nothing useful remains to be done if stderr itself is broken.
        with suppress(OSError, ValueError):
            sys.stderr.write(f"Foreman could not write a log record ({reason})\n")


class _FileHandler(_SafeErrors, RotatingFileHandler):
    pass


class _ConsoleHandler(_SafeErrors, logging.StreamHandler[TextIO]):
    pass


class LoggingSession:
    """Handlers installed by :func:`configure_logging`."""

    def __init__(self, handlers: list[logging.Handler], previous_level: int) -> None:
        self._handlers = handlers
        self._previous_level = previous_level

    def close(self) -> None:
        """Detach and close the handlers. Safe to call more than once."""
        if not self._handlers:
            return
        root = logging.getLogger()
        for handler in self._handlers:
            root.removeHandler(handler)
            handler.close()
        root.setLevel(self._previous_level)
        self._handlers = []


def configure_logging(
    paths: AppPaths, settings: LoggingSettings, redactor: Redactor
) -> LoggingSession:
    """Send redacted logs to a rotating file and, optionally, the console.

    Call once at startup and ``close()`` the result on shutdown.
    """
    paths.ensure()
    file_handler = _FileHandler(
        paths.logs / LOG_FILE_NAME,
        maxBytes=settings.max_file_mb * 1024 * 1024,
        backupCount=settings.backup_count,
        encoding="utf-8",
        # Unpaired surrogates from process output must not drop a record.
        errors="backslashreplace",
    )
    file_handler.setFormatter(JsonFormatter(redactor))
    handlers: list[logging.Handler] = [file_handler]

    # A windowed (no console) Windows process has no stderr.
    if settings.console and sys.stderr is not None:
        console = _ConsoleHandler(sys.stderr)
        console.setFormatter(ConsoleFormatter(redactor))
        handlers.append(console)

    root = logging.getLogger()
    session = LoggingSession(handlers, root.level)
    for handler in handlers:
        root.addHandler(handler)
    root.setLevel(settings.level.value)
    return session
