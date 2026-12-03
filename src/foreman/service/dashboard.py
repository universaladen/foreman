"""What is happening across all projects, in one look."""

from collections import Counter
from dataclasses import dataclass
from datetime import timedelta

from foreman import __version__
from foreman.core.planning import DRAFT_PREFIX
from foreman.domain.base import MANUAL_BACKEND, TaskId, utc_now
from foreman.domain.events import Event
from foreman.domain.project import Objective
from foreman.domain.run import TaskRun
from foreman.domain.task import Task, TaskStatus
from foreman.persistence.database import Database

_WORKING = (TaskStatus.RUNNING, TaskStatus.VERIFYING)
_NEEDS_YOU = (TaskStatus.REVIEWING, TaskStatus.BLOCKED, TaskStatus.AWAITING_APPROVAL)


@dataclass(frozen=True)
class RunningTask:
    task: Task
    project: str
    engine: str
    """Backend and model of the latest attempt, or empty before one starts."""
    elapsed: timedelta
    attempt: int


@dataclass(frozen=True)
class WaitingTask:
    task: Task
    project: str
    why: str
    """What is needed from you."""


@dataclass(frozen=True)
class Dashboard:
    projects: int
    objectives: int
    tasks: int
    done: int
    by_status: dict[TaskStatus, int]
    running: tuple[RunningTask, ...]
    waiting: tuple[WaitingTask, ...]
    recent: tuple[tuple[int, Event], ...]
    """Newest last."""
    memory_notes: int
    titles: dict[str, str]
    """Each task's title by id, for naming the task an event is about."""
    version: str
    problems: tuple[str, ...]
    """Things that need attention, such as agent files that could not be read."""


def is_draft(objective: Objective) -> bool:
    return objective.text.startswith(DRAFT_PREFIX)


def engine_of(run: TaskRun | None) -> str:
    if run is None or run.backend_id == MANUAL_BACKEND:
        return ""
    return f"{run.backend_id}:{run.model}" if run.model else run.backend_id


_WHY = {
    TaskStatus.REVIEWING: "ready for your review",
    TaskStatus.BLOCKED: "blocked; retry or cancel",
    TaskStatus.AWAITING_APPROVAL: "waiting for your approval",
}


class DashboardService:
    def __init__(self, database: Database, problems: tuple[str, ...] = ()) -> None:
        self._database = database
        self.problems = problems

    def latest_event(self) -> int:
        """The newest event number, to notice that something changed."""
        with self._database.read() as session:
            events = session.events(limit=1)
        return events[-1][0] if events else 0

    def running(self, task_id: TaskId | None = None) -> tuple[RunningTask, ...]:
        """Tasks being worked on or checked right now."""
        found = []
        with self._database.read() as session:
            names = {p.id: p.name for p in session.projects()}
            drafts = {o.id for o in session.objectives() if is_draft(o)}
            for task in session.tasks():
                if task.status not in _WORKING or task.objective_id in drafts:
                    continue
                if task_id and task.id != task_id:
                    continue
                run = session.latest_run(task.id)
                elapsed = (utc_now() - run.started_at) if run else timedelta()
                found.append(
                    RunningTask(
                        task,
                        names.get(task.project_id, "?"),
                        engine_of(run),
                        elapsed,
                        run.attempt if run else 0,
                    )
                )
        return tuple(found)

    def overview(self, recent: int = 15) -> Dashboard:
        with self._database.read() as session:
            projects = session.projects()
            names = {p.id: p.name for p in projects}
            objectives = session.objectives()
            drafts = {o.id for o in objectives if is_draft(o)}
            tasks = [t for t in session.tasks() if t.objective_id not in drafts]
            waiting = tuple(
                WaitingTask(t, names.get(t.project_id, "?"), _WHY[t.status])
                for t in tasks
                if t.status in _NEEDS_YOU
            )
            events = session.events(limit=recent)
            notes = sum(len(session.memories(p.id, limit=10_000)) for p in projects)
        counts = Counter(task.status for task in tasks)
        return Dashboard(
            projects=len(projects),
            objectives=len(objectives) - len(drafts),
            tasks=len(tasks),
            done=counts[TaskStatus.DONE],
            by_status=dict(counts),
            running=self.running(),
            waiting=waiting,
            recent=tuple(events),
            memory_notes=notes,
            titles={task.id: task.title for task in tasks},
            version=__version__,
            problems=self.problems,
        )
