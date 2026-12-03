"""Reading and writing records inside one database transaction."""

import hashlib
import json
import sqlite3
from typing import Literal

from foreman.domain.base import (
    ApprovalId,
    DomainModel,
    MemoryId,
    ObjectiveId,
    ProjectId,
    RunId,
    TaskId,
)
from foreman.domain.errors import ConflictError, NotFoundError
from foreman.domain.events import Event
from foreman.domain.evidence import CheckResult, DiffReport, ReviewResult, RunEvidence, SignOff
from foreman.domain.memory import MemoryEntry, MemoryHit
from foreman.domain.project import Objective, Project
from foreman.domain.run import TaskRun
from foreman.domain.safety import Approval, ApprovalStatus
from foreman.domain.task import Task

Kind = Literal["project", "objective", "task", "memory", "approval"]
Evidence = CheckResult | DiffReport | ReviewResult | SignOff

_ID_QUERIES: dict[Kind, str] = {
    "project": "SELECT id FROM projects WHERE substr(id, 1, ?) = ? LIMIT 2",
    "objective": "SELECT id FROM objectives WHERE substr(id, 1, ?) = ? LIMIT 2",
    "task": "SELECT id FROM tasks WHERE substr(id, 1, ?) = ? LIMIT 2",
    "memory": "SELECT id FROM memories WHERE substr(id, 1, ?) = ? LIMIT 2",
    "approval": "SELECT id FROM approvals WHERE substr(id, 1, ?) = ? LIMIT 2",
}

_NEWEST_EVENTS = (
    "SELECT seq, data FROM events WHERE seq > :after AND (:task IS NULL OR task_id = :task) "
    "ORDER BY seq DESC LIMIT :limit"
)
_NEXT_EVENTS = (
    "SELECT seq, data FROM events WHERE seq > :after AND (:task IS NULL OR task_id = :task) "
    "ORDER BY seq ASC LIMIT :limit"
)


class Session:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._db = connection
        self.recorded: list[Event] = []
        """Events written in this transaction, delivered after it commits."""

    def _rows(self, sql: str, parameters: tuple[object, ...] = ()) -> list[str]:
        return [row[0] for row in self._db.execute(sql, parameters)]

    def _one(self, sql: str, key: str, what: str) -> str:
        rows = self._rows(sql, (key,))
        if not rows:
            raise NotFoundError(f"no {what} with id {key}")
        return rows[0]

    def _insert(self, sql: str, parameters: tuple[object, ...], record: DomainModel) -> None:
        try:
            self._db.execute(sql, parameters)
        except sqlite3.IntegrityError as error:
            raise ConflictError(f"cannot add {type(record).__name__}: {error}") from error

    def resolve_id(self, kind: Kind, prefix: str) -> str:
        """Expand an unambiguous identifier prefix."""
        matches = self._rows(_ID_QUERIES[kind], (len(prefix), prefix)) if prefix else []
        if not matches:
            raise NotFoundError(f"no {kind} matches {prefix!r}")
        if len(matches) > 1:
            raise ConflictError(f"{prefix!r} matches more than one {kind}; type more of it")
        return matches[0]

    # Projects and objectives

    def add_project(self, project: Project) -> None:
        self._insert(
            "INSERT INTO projects (id, root_path, data) VALUES (?, ?, ?)",
            (project.id, project.root_path, project.model_dump_json()),
            project,
        )

    def save_project(self, project: Project) -> None:
        cursor = self._db.execute(
            "UPDATE projects SET data = ? WHERE id = ?", (project.model_dump_json(), project.id)
        )
        if cursor.rowcount != 1:
            raise NotFoundError(f"no project with id {project.id}")

    def project(self, project_id: ProjectId) -> Project:
        data = self._one("SELECT data FROM projects WHERE id = ?", project_id, "project")
        return Project.model_validate_json(data)

    def projects(self) -> list[Project]:
        rows = self._rows("SELECT data FROM projects ORDER BY rowid")
        return [Project.model_validate_json(data) for data in rows]

    def add_objective(self, objective: Objective) -> None:
        self._insert(
            "INSERT INTO objectives (id, project_id, data) VALUES (?, ?, ?)",
            (objective.id, objective.project_id, objective.model_dump_json()),
            objective,
        )

    def objective(self, objective_id: ObjectiveId) -> Objective:
        data = self._one("SELECT data FROM objectives WHERE id = ?", objective_id, "objective")
        return Objective.model_validate_json(data)

    def objectives(self) -> list[Objective]:
        rows = self._rows("SELECT data FROM objectives ORDER BY rowid")
        return [Objective.model_validate_json(data) for data in rows]

    # Tasks

    def add_task(self, task: Task, position: int) -> None:
        self._insert(
            "INSERT INTO tasks (id, project_id, objective_id, position, status, data) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                task.id,
                task.project_id,
                task.objective_id,
                position,
                task.status.value,
                task.model_dump_json(),
            ),
            task,
        )

    def save_task(self, task: Task) -> None:
        cursor = self._db.execute(
            "UPDATE tasks SET status = ?, data = ? WHERE id = ?",
            (task.status.value, task.model_dump_json(), task.id),
        )
        if cursor.rowcount != 1:
            raise NotFoundError(f"no task with id {task.id}")

    def task(self, task_id: TaskId) -> Task:
        data = self._one("SELECT data FROM tasks WHERE id = ?", task_id, "task")
        return Task.model_validate_json(data)

    def tasks(self, objective_id: ObjectiveId | None = None) -> list[Task]:
        """Tasks in plan order, oldest objective first."""
        rows = self._db.execute(
            "SELECT t.data FROM tasks AS t JOIN objectives AS o ON o.id = t.objective_id "
            "WHERE :objective IS NULL OR t.objective_id = :objective "
            "ORDER BY o.rowid, t.position",
            {"objective": objective_id},
        )
        return [Task.model_validate_json(row[0]) for row in rows]

    # Runs and evidence

    def add_run(self, run: TaskRun) -> None:
        self._insert(
            "INSERT INTO runs (id, task_id, attempt, data) VALUES (?, ?, ?, ?)",
            (run.id, run.task_id, run.attempt, run.model_dump_json()),
            run,
        )

    def save_run(self, run: TaskRun) -> None:
        cursor = self._db.execute(
            "UPDATE runs SET data = ? WHERE id = ?", (run.model_dump_json(), run.id)
        )
        if cursor.rowcount != 1:
            raise NotFoundError(f"no run with id {run.id}")

    def runs(self, task_id: TaskId) -> list[TaskRun]:
        rows = self._rows("SELECT data FROM runs WHERE task_id = ? ORDER BY attempt", (task_id,))
        return [TaskRun.model_validate_json(data) for data in rows]

    def all_runs(self) -> list[TaskRun]:
        rows = self._rows("SELECT data FROM runs ORDER BY rowid")
        return [TaskRun.model_validate_json(data) for data in rows]

    def latest_run(self, task_id: TaskId) -> TaskRun | None:
        runs = self.runs(task_id)
        return runs[-1] if runs else None

    def add_evidence(self, record: Evidence) -> None:
        match record:
            case CheckResult():
                kind = "check"
            case DiffReport():
                kind = "diff"
            case ReviewResult():
                kind = "review"
            case SignOff():
                kind = "sign_off"
        self._insert(
            "INSERT INTO evidence (run_id, kind, data) VALUES (?, ?, ?)",
            (record.run_id, kind, record.model_dump_json()),
            record,
        )

    def evidence(self, run_id: RunId) -> RunEvidence:
        found: dict[str, list[str]] = {"check": [], "diff": [], "review": [], "sign_off": []}
        query = "SELECT kind, data FROM evidence WHERE run_id = ? ORDER BY seq"
        for kind, data in self._db.execute(query, (run_id,)):
            found[kind].append(data)
        return RunEvidence(
            run_id=run_id,
            checks=tuple(CheckResult.model_validate_json(d) for d in found["check"]),
            diffs=tuple(DiffReport.model_validate_json(d) for d in found["diff"]),
            reviews=tuple(ReviewResult.model_validate_json(d) for d in found["review"]),
            sign_offs=tuple(SignOff.model_validate_json(d) for d in found["sign_off"]),
        )

    # Events

    def record(self, event: Event) -> None:
        self._insert(
            "INSERT INTO events (id, type, project_id, task_id, run_id, data) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                event.id,
                event.type,
                event.project_id,
                event.task_id,
                event.run_id,
                event.model_dump_json(),
            ),
            event,
        )
        self._chain(event.model_dump_json())
        self.recorded.append(event)

    def events(
        self, *, after: int = 0, task_id: TaskId | None = None, limit: int = 200
    ) -> list[tuple[int, Event]]:
        """Up to ``limit`` events newer than sequence number ``after``, oldest first.

        With ``after=0`` the most recent ones are returned.
        """
        newest = not after
        query = _NEWEST_EVENTS if newest else _NEXT_EVENTS
        parameters = {"after": after, "task": task_id, "limit": limit}
        rows = list(self._db.execute(query, parameters))
        if newest:
            rows.reverse()
        return [(seq, Event.model_validate_json(data)) for seq, data in rows]

    # Memory

    def add_memory(self, entry: MemoryEntry) -> None:
        self._insert(
            "INSERT INTO memories (id, project_id, kind, trust, source_run_id, created_at, data) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                entry.id,
                entry.project_id,
                entry.kind.value,
                entry.trust.value,
                entry.source_run_id,
                entry.created_at.isoformat(),
                entry.model_dump_json(),
            ),
            entry,
        )
        self._index_memory(entry)

    def save_memory(self, entry: MemoryEntry) -> None:
        cursor = self._db.execute(
            "UPDATE memories SET kind = ?, trust = ?, data = ? WHERE id = ?",
            (entry.kind.value, entry.trust.value, entry.model_dump_json(), entry.id),
        )
        if cursor.rowcount != 1:
            raise NotFoundError(f"no memory with id {entry.id}")
        self._db.execute("DELETE FROM memory_search WHERE memory_id = ?", (entry.id,))
        self._index_memory(entry)

    def _index_memory(self, entry: MemoryEntry) -> None:
        self._db.execute(
            "INSERT INTO memory_search (title, body, tags, memory_id) VALUES (?, ?, ?, ?)",
            (entry.title, entry.body, " ".join(sorted(entry.tags)), entry.id),
        )

    def memory(self, memory_id: MemoryId) -> MemoryEntry:
        data = self._one("SELECT data FROM memories WHERE id = ?", memory_id, "memory")
        return MemoryEntry.model_validate_json(data)

    def memories(self, project_id: ProjectId, *, limit: int = 200) -> list[MemoryEntry]:
        """Newest first."""
        rows = self._rows(
            "SELECT data FROM memories WHERE project_id = ? ORDER BY created_at DESC, rowid DESC "
            "LIMIT ?",
            (project_id, limit),
        )
        return [MemoryEntry.model_validate_json(data) for data in rows]

    def forget_memory(self, memory_id: MemoryId) -> None:
        cursor = self._db.execute("DELETE FROM memories WHERE id = ?", (memory_id,))
        if cursor.rowcount != 1:
            raise NotFoundError(f"no memory with id {memory_id}")
        self._db.execute("DELETE FROM memory_search WHERE memory_id = ?", (memory_id,))

    def search_memory(
        self, project_id: ProjectId, match: str, *, limit: int = 30
    ) -> list[MemoryHit]:
        """Entries of one project matching an FTS5 expression, best first.

        ``match`` must already be a safe expression (see ``core.memory.match_expression``).
        The score is higher for better matches.
        """
        if not match:
            return []
        rows = self._db.execute(
            "SELECT m.data, bm25(memory_search, 6.0, 1.0, 3.0) AS rank "
            "FROM memory_search JOIN memories AS m ON m.id = memory_search.memory_id "
            "WHERE memory_search MATCH :match AND m.project_id = :project "
            "ORDER BY rank LIMIT :limit",
            {"match": match, "project": project_id, "limit": limit},
        )
        return [
            MemoryHit(entry=MemoryEntry.model_validate_json(data), score=-rank)
            for data, rank in rows
        ]

    def _chain(self, data: str) -> None:
        """Extend the chain with the event just inserted."""
        (seq,) = self._db.execute("SELECT max(seq) FROM events").fetchone()
        previous = self._rows("SELECT digest FROM event_chain ORDER BY seq DESC LIMIT 1")
        digest = _digest(previous[0] if previous else "", data)
        self._db.execute("INSERT INTO event_chain (seq, digest) VALUES (?, ?)", (seq, digest))

    def verify_chain(self) -> tuple[int, int, int | None]:
        """Recompute the chain.

        Returns how many events it covers, how many older ones predate it, and the number
        of the first event that does not match (or is missing), if any.
        """
        events = dict(self._db.execute("SELECT seq, data FROM events"))
        chain = list(self._db.execute("SELECT seq, digest FROM event_chain ORDER BY seq"))
        if not chain:
            return 0, len(events), None
        first = chain[0][0]
        older = sum(1 for seq in events if seq < first)
        previous = ""
        checked = 0
        for seq, digest in chain:
            data = events.get(seq)
            if data is None or _digest(previous, data) != digest:
                return checked, older, seq
            previous = digest
            checked += 1
        covered = {seq for seq, _ in chain}
        unchained = sorted(seq for seq in events if seq >= first and seq not in covered)
        return checked, older, unchained[0] if unchained else None

    # Approvals

    def add_approval(self, approval: Approval) -> None:
        self._insert(
            "INSERT INTO approvals (id, project_id, task_id, run_id, status, command, data) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                approval.id,
                approval.project_id,
                approval.task_id,
                approval.run_id,
                approval.status.value,
                _command_key(approval.command),
                approval.model_dump_json(),
            ),
            approval,
        )

    def save_approval(self, approval: Approval) -> None:
        cursor = self._db.execute(
            "UPDATE approvals SET status = ?, data = ? WHERE id = ?",
            (approval.status.value, approval.model_dump_json(), approval.id),
        )
        if cursor.rowcount != 1:
            raise NotFoundError(f"no approval with id {approval.id}")

    def approval(self, approval_id: ApprovalId) -> Approval:
        data = self._one("SELECT data FROM approvals WHERE id = ?", approval_id, "approval")
        return Approval.model_validate_json(data)

    def approvals(
        self,
        *,
        status: ApprovalStatus | None = None,
        project_id: ProjectId | None = None,
        run_id: RunId | None = None,
        command: tuple[str, ...] | None = None,
    ) -> list[Approval]:
        """Matching approvals, oldest first."""
        rows = self._db.execute(
            "SELECT data FROM approvals WHERE (:status IS NULL OR status = :status) "
            "AND (:project IS NULL OR project_id = :project) "
            "AND (:run IS NULL OR run_id = :run) "
            "AND (:command IS NULL OR command = :command) ORDER BY rowid",
            {
                "status": status.value if status else None,
                "project": project_id,
                "run": run_id,
                "command": None if command is None else _command_key(command),
            },
        )
        return [Approval.model_validate_json(row[0]) for row in rows]


def _command_key(command: tuple[str, ...]) -> str:
    return json.dumps(list(command))


def _digest(previous: str, data: str) -> str:
    return hashlib.sha256(f"{previous}\n{data}".encode()).hexdigest()
