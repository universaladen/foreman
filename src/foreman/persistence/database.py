"""SQLite connection, transactions, migrations and event delivery.

Several Foreman processes may share one database (for example a command typed
while the engine runs). Every change happens in an immediate transaction, so a
read followed by a write cannot interleave with another process.
"""

import logging
import sqlite3
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from importlib import resources
from pathlib import Path

from foreman.domain.errors import ConfigError
from foreman.domain.events import Event
from foreman.persistence.session import Session

log = logging.getLogger(__name__)

EventListener = Callable[[Event], None]

_BUSY_TIMEOUT_SECONDS = 15.0


def _migrations() -> list[tuple[int, str]]:
    folder = resources.files("foreman.persistence.migrations")
    scripts = sorted(
        (item for item in folder.iterdir() if item.name.endswith(".sql")),
        key=lambda item: item.name,
    )
    found = [(int(item.name.split("_")[0]), item.read_text(encoding="utf-8")) for item in scripts]
    if [number for number, _ in found] != list(range(1, len(found) + 1)):
        raise ConfigError("database migrations must be numbered 1, 2, 3 without gaps")
    return found


def _statements(script: str) -> Iterator[str]:
    """Split a script so it can run inside one transaction."""
    pending = ""
    for line in script.splitlines(keepends=True):
        if not pending and (not line.strip() or line.lstrip().startswith("--")):
            continue
        pending += line
        if sqlite3.complete_statement(pending):
            yield pending
            pending = ""
    if pending.strip():
        raise ConfigError("migration ends with an incomplete statement")


class Database:
    def __init__(self, path: Path) -> None:
        self._lock = threading.RLock()
        self._listeners: list[EventListener] = []
        self._in_use = False
        try:
            self._connection = sqlite3.connect(
                path,
                timeout=_BUSY_TIMEOUT_SECONDS,
                isolation_level=None,  # transactions are managed explicitly
                check_same_thread=False,  # guarded by self._lock
            )
        except sqlite3.Error as error:
            raise ConfigError(f"cannot open database {path}: {error}") from error
        try:
            self._connection.execute("PRAGMA foreign_keys = ON")
            self._connection.execute("PRAGMA journal_mode = WAL")
            # Survive power loss, not only a crashed process.
            self._connection.execute("PRAGMA synchronous = FULL")
            self._migrate()
        except sqlite3.Error as error:
            self._connection.close()
            raise ConfigError(f"cannot open database {path}: {error}") from error
        except ConfigError:
            self._connection.close()
            raise

    def _migrate(self) -> None:
        migrations = _migrations()
        with self._atomic("BEGIN IMMEDIATE"):
            (current,) = self._connection.execute("PRAGMA user_version").fetchone()
            if current > len(migrations):
                raise ConfigError(
                    f"database version {current} is newer than this Foreman supports "
                    f"({len(migrations)}); update Foreman"
                )
            for number, script in migrations[current:]:
                for statement in _statements(script):
                    self._connection.execute(statement)
                self._connection.execute(f"PRAGMA user_version = {number:d}")
                log.info("applied database migration %d", number)

    @contextmanager
    def _atomic(self, begin: str) -> Iterator[None]:
        self._connection.execute(begin)
        try:
            yield
            self._connection.execute("COMMIT")
        except BaseException:
            # SQLite may already have rolled back after some errors.
            with suppress(sqlite3.OperationalError):
                self._connection.execute("ROLLBACK")
            raise

    @contextmanager
    def _session(self, begin: str) -> Iterator[Session]:
        with self._lock:
            if self._in_use:
                raise RuntimeError("database transactions cannot be nested")
            self._in_use = True
            try:
                with self._atomic(begin):
                    session = Session(self._connection)
                    yield session
            finally:
                self._in_use = False
        # Only reached after a successful commit.
        for event in session.recorded:
            self._publish(event)

    @contextmanager
    def transaction(self) -> Iterator[Session]:
        """Read and write atomically. Rolls back if the block raises."""
        with self._session("BEGIN IMMEDIATE") as session:
            yield session

    @contextmanager
    def read(self) -> Iterator[Session]:
        """A consistent snapshot that does not block writers."""
        with self._session("BEGIN DEFERRED") as session:
            yield session

    def subscribe(self, listener: EventListener) -> Callable[[], None]:
        """Call ``listener`` after each committed event from this process."""
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    def _publish(self, event: Event) -> None:
        for listener in tuple(self._listeners):
            try:
                listener(event)
            except Exception:
                # A broken subscriber must not undo or interrupt committed work.
                log.exception("event listener failed", extra={"event_type": event.type})

    def close(self) -> None:
        with self._lock:
            self._connection.close()
