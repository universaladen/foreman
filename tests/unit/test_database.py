import sqlite3
from pathlib import Path

import pytest

from foreman.domain.base import ObjectiveId, ProjectId, RunId, TaskId
from foreman.domain.errors import ConfigError, ConflictError, NotFoundError
from foreman.domain.events import Event
from foreman.domain.evidence import SignOff
from foreman.domain.project import Objective, Project
from foreman.domain.run import TaskRun
from foreman.domain.task import ManualCheck, Task
from foreman.persistence import database as database_module
from foreman.persistence.database import Database


def make_project(name: str = "p", root: str = "C:\\work\\p") -> Project:
    return Project(name=name, root_path=root)


@pytest.fixture
def db(tmp_path: Path) -> Database:
    return Database(tmp_path / "foreman.db")


def seed(db: Database) -> tuple[Task, TaskRun]:
    project = make_project()
    objective = Objective(project_id=project.id, text="o")
    task = Task(
        project_id=project.id,
        objective_id=objective.id,
        title="t",
        description="d",
        agent="coding",
        writes_files=False,
        acceptance_checks=(ManualCheck(description="ok"),),
    )
    run = TaskRun(
        task_id=task.id, attempt=1, agent="user", backend_id="manual", selection_reason="r"
    )
    with db.transaction() as session:
        session.add_project(project)
        session.add_objective(objective)
        session.add_task(task, 0)
        session.add_run(run)
    return task, run


def test_records_survive_reopening(tmp_path: Path) -> None:
    first = Database(tmp_path / "foreman.db")
    task, run = seed(first)
    check = task.acceptance_checks[0]
    with first.transaction() as session:
        session.add_evidence(SignOff(run_id=run.id, check_id=check.id, approved=True))
    first.close()

    second = Database(tmp_path / "foreman.db")
    with second.read() as session:
        assert session.task(task.id) == task
        assert session.runs(task.id) == [run]
        assert session.latest_run(task.id) == run
        assert session.evidence(run.id).sign_offs[0].approved
        assert [p.name for p in session.projects()] == ["p"]
        assert session.objectives()[0] == session.objective(task.objective_id)
        assert session.tasks() == session.tasks(task.objective_id) == [task]
    second.close()


def test_a_failed_transaction_changes_nothing(db: Database) -> None:
    seen: list[Event] = []
    db.subscribe(seen.append)
    with pytest.raises(RuntimeError), db.transaction() as session:
        session.add_project(make_project())
        session.record(Event(type="project.added"))
        raise RuntimeError("stop")
    with db.read() as session:
        assert session.projects() == []
        assert session.events() == []
    assert seen == []


def test_listeners_hear_events_only_after_commit(
    db: Database, caplog: pytest.LogCaptureFixture
) -> None:
    seen: list[str] = []

    def broken(event: Event) -> None:
        raise ValueError("listener bug")

    db.subscribe(broken)
    unsubscribe = db.subscribe(lambda event: seen.append(event.type))
    with db.transaction() as session:
        session.record(Event(type="a.b"))
        assert seen == []
    assert seen == ["a.b"]
    assert "event listener failed" in caplog.text
    unsubscribe()
    with db.transaction() as session:
        session.record(Event(type="a.c"))
    assert seen == ["a.b"]


def test_nested_transactions_are_refused(db: Database) -> None:
    with db.transaction(), pytest.raises(RuntimeError, match="nested"), db.read():
        pass
    with db.read():
        pass


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE events SET type = 'x.y'",
        "DELETE FROM events",
        "UPDATE evidence SET kind = 'diff'",
        "DELETE FROM evidence",
    ],
)
def test_history_cannot_be_rewritten(tmp_path: Path, statement: str) -> None:
    db = Database(tmp_path / "foreman.db")
    task, run = seed(db)
    with db.transaction() as session:
        session.record(Event(type="a.b"))
        session.add_evidence(
            SignOff(run_id=run.id, check_id=task.acceptance_checks[0].id, approved=True)
        )
    db.close()
    raw = sqlite3.connect(tmp_path / "foreman.db")
    try:
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            raw.execute(statement)
    finally:
        raw.close()


def test_event_pages(db: Database) -> None:
    with db.transaction() as session:
        for index in range(5):
            session.record(Event(type="a.b", task_id=TaskId(f"task_{index % 2}")))
    with db.read() as session:
        assert [seq for seq, _ in session.events(limit=2)] == [4, 5]
        assert [seq for seq, _ in session.events(after=1, limit=2)] == [2, 3]
        assert [seq for seq, _ in session.events(task_id=TaskId("task_1"))] == [2, 4]


def test_conflicts_and_missing_records(db: Database) -> None:
    task, run = seed(db)
    with pytest.raises(ConflictError), db.transaction() as session:
        session.add_project(make_project("other", "c:\\WORK\\p"))
    with pytest.raises(ConflictError), db.transaction() as session:
        session.add_run(run.evolve(id=RunId("run_other")))
    with db.read() as session:
        with pytest.raises(NotFoundError):
            session.project(ProjectId("proj_x"))
        with pytest.raises(NotFoundError):
            session.objective(ObjectiveId("obj_x"))
        assert session.latest_run(TaskId("task_x")) is None
    with pytest.raises(NotFoundError), db.transaction() as session:
        session.save_task(task.evolve(id=TaskId("task_x")))
    with pytest.raises(NotFoundError), db.transaction() as session:
        session.save_run(run.evolve(id=RunId("run_x")))


def test_id_prefixes(db: Database) -> None:
    task, _ = seed(db)
    with db.transaction() as session:
        session.add_task(task.evolve(id=TaskId(task.id + "x")), 1)
    with db.read() as session:
        assert session.resolve_id("task", task.id + "x") == task.id + "x"
        with pytest.raises(ConflictError, match="more than one"):
            session.resolve_id("task", "task_")
        for unknown in ("", "nope", "task_%", "TASK_"):
            with pytest.raises(NotFoundError):
                session.resolve_id("task", unknown)


def test_newer_database_is_refused(tmp_path: Path) -> None:
    raw = sqlite3.connect(tmp_path / "foreman.db")
    raw.execute("PRAGMA user_version = 99")
    raw.close()
    with pytest.raises(ConfigError, match="newer"):
        Database(tmp_path / "foreman.db")


def test_unusable_database_files_are_reported(tmp_path: Path) -> None:
    (tmp_path / "junk.db").write_bytes(b"this is not a database" * 100)
    with pytest.raises(ConfigError, match="cannot open"):
        Database(tmp_path / "junk.db")
    with pytest.raises(ConfigError, match="cannot open"):
        Database(tmp_path / "missing" / "foreman.db")


@pytest.mark.parametrize(
    ("script", "error"),
    [
        ("CREATE TABLE a (x);\nCREATE TABLE a (x);\n", "cannot open"),
        ("CREATE TABLE a (x);\nCREATE TABLE b (", "incomplete"),
    ],
)
def test_failed_migration_leaves_no_partial_schema(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, script: str, error: str
) -> None:
    monkeypatch.setattr(database_module, "_migrations", lambda: [(1, script)])
    with pytest.raises(ConfigError, match=error):
        Database(tmp_path / "foreman.db")
    raw = sqlite3.connect(tmp_path / "foreman.db")
    try:
        assert raw.execute("SELECT count(*) FROM sqlite_master").fetchone() == (0,)
        assert raw.execute("PRAGMA user_version").fetchone() == (0,)
    finally:
        raw.close()
