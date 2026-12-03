"""Record what an executor reports about its running attempt."""

from pydantic import JsonValue

from foreman.core.ledger import emit
from foreman.domain.base import TaskId
from foreman.domain.run import Usage
from foreman.persistence.database import Database
from foreman.security.redaction import Redactor


class RunReporter:
    def __init__(self, database: Database, redactor: Redactor, task_id: TaskId) -> None:
        self._database = database
        self._redactor = redactor
        self._task_id = task_id

    def _update(self, **changes: object) -> None:
        with self._database.transaction() as session:
            run = session.latest_run(self._task_id)
            if run is not None:
                session.save_run(run.evolve(**changes))

    def session(self, session_id: str, model: str | None) -> None:
        self._update(session_id=session_id or None, model=model)

    def usage(self, usage: Usage) -> None:
        self._update(usage=usage)

    def activity(self, kind: str, **details: JsonValue) -> None:
        # Redaction keeps JSON-compatible values JSON-compatible.
        safe = {
            name: self._redactor.redact_text(value) if isinstance(value, str) else value
            for name, value in details.items()
        }
        with self._database.transaction() as session:
            task = session.task(self._task_id)
            emit(session, f"engine.{kind}", task, session.latest_run(task.id), **safe)
