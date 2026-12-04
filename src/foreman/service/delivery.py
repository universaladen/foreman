"""Reading what Foreman changed, and adding accepted work to the user's own branch."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from foreman.core.rollback import accepted_work
from foreman.domain.base import ObjectiveId, TaskId
from foreman.domain.errors import ConflictError, WorkspaceError
from foreman.domain.events import Event
from foreman.domain.project import Objective, Project
from foreman.domain.task import Task, TaskStatus
from foreman.persistence.database import Database
from foreman.persistence.session import Session
from foreman.tools.locks import exclusive_lock
from foreman.workspace.worktrees import Added, Worktrees, integration_branch

_FINISHED = (TaskStatus.DONE, TaskStatus.CANCELLED)
_LIMIT = 60_000


class DeliveryState(StrEnum):
    UNFINISHED = "unfinished"
    NOTHING = "nothing"
    """Finished without changing any file."""
    WAITING = "waiting"
    """Accepted work that the user's branch does not have yet."""
    ADDED = "added"


@dataclass(frozen=True)
class Changes:
    files: tuple[str, ...] = ()
    diff: str = ""
    cut: bool = False
    """The difference was too long to show whole."""


@dataclass(frozen=True)
class Delivery:
    state: DeliveryState
    changes: Changes = Changes()
    """What adding would change."""
    branch: str | None = None
    """The branch the user has checked out."""


@dataclass(frozen=True)
class _Work:
    project: Project
    objective: Objective
    tasks: tuple[Task, ...]
    start: str | None
    """The commit the accepted changes began from, if any task changed files."""

    @property
    def finished(self) -> bool:
        return all(t.status in _FINISHED for t in self.tasks) and any(
            t.status is TaskStatus.DONE for t in self.tasks
        )


class DeliveryService:
    def __init__(self, database: Database, worktrees: Worktrees, locks: Path) -> None:
        self._database = database
        self._worktrees = worktrees
        self._locks = locks

    def _objective(self, session: Session, reference: str) -> Objective:
        return session.objective(ObjectiveId(session.resolve_id("objective", reference)))

    def _load(self, reference: str) -> _Work:
        with self._database.read() as session:
            objective = self._objective(session, reference)
            tasks = tuple(session.tasks(objective.id))
            changed = []
            for task in tasks:
                accepted = accepted_work(session, task) if task.writes_files else None
                if accepted and accepted.base != accepted.head:
                    changed.append(accepted)
            first = min(changed, key=lambda a: a.run.started_at, default=None)
            project = session.project(objective.project_id)
        return _Work(project, objective, tasks, first.base if first else None)

    def _changes(self, repo: Path, base: str, head: str) -> Changes:
        files = tuple(self._worktrees.changed_files(repo, base, head))
        text = self._worktrees.diff_text(repo, base, head)
        return Changes(files, text[:_LIMIT], len(text) > _LIMIT)

    def task_changes(self, reference: str) -> Changes:
        """What the latest attempt at a task changed."""
        with self._database.read() as session:
            task = session.task(TaskId(session.resolve_id("task", reference)))
            project = session.project(task.project_id)
            run = session.latest_run(task.id)
            diff = session.evidence(run.id).diff if run else None
        if diff is None:
            return Changes()
        return self._changes(Path(project.root_path), diff.base_commit, diff.head_commit)

    def preview(self, reference: str) -> Changes:
        """What the user's branch would gain once this task, and all before it, were added."""
        with self._database.read() as session:
            task = session.task(TaskId(session.resolve_id("task", reference)))
            project = session.project(task.project_id)
            run = session.latest_run(task.id)
            diff = session.evidence(run.id).diff if run else None
        repo = Path(project.root_path)
        if task.writes_files and diff is not None:
            head = diff.head_commit
        else:
            head = self._worktrees.integration_head(repo, task.objective_id)
        return self._changes(repo, self._worktrees.common_ancestor(repo, "HEAD", head), head)

    def status(self, reference: str) -> Delivery:
        """Whether an objective's work has reached the user's branch."""
        work = self._load(reference)
        if not work.finished:
            return Delivery(DeliveryState.UNFINISHED)
        if work.start is None:
            return Delivery(DeliveryState.NOTHING)
        repo = Path(work.project.root_path)
        branch = self._worktrees.current_branch(repo)
        head = self._worktrees.integration_head(repo, work.objective.id)
        if self._worktrees.is_ancestor(repo, head, "HEAD"):
            return Delivery(DeliveryState.ADDED, branch=branch)
        base = self._worktrees.common_ancestor(repo, "HEAD", head)
        return Delivery(DeliveryState.WAITING, self._changes(repo, base, head), branch)

    @contextmanager
    def _still(self, tasks: tuple[Task, ...]) -> Iterator[None]:
        """Hold every task's lock so nothing reopens or rolls back meanwhile."""
        if not tasks:
            yield
            return
        with exclusive_lock(self._locks, tasks[0].id), self._still(tasks[1:]):
            yield

    def add_to_project(self, reference: str) -> Added:
        """Add a finished objective's work to the branch the user has checked out."""
        with self._still(self._load(reference).tasks):
            work = self._load(reference)
            if not work.finished:
                raise ConflictError("this work is not finished; review every task first")
            if work.start is None:
                raise ConflictError("this work changed no files, so there is nothing to add")
            repo = Path(work.project.root_path)
            if not repo.is_dir():
                raise WorkspaceError(f"the project folder is missing: {repo}")
            added = self._worktrees.add_to_checkout(repo, work.objective.id, work.start)
            with self._database.transaction() as session:
                session.record(
                    Event(
                        type="objective.added_to_project",
                        project_id=work.project.id,
                        payload={
                            "objective": work.objective.id,
                            "source": integration_branch(work.objective.id),
                            "branch": added.branch,
                            "previous": added.previous,
                            "commit": added.commit,
                        },
                    )
                )
        return added
