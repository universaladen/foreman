"""Undo accepted work, on Foreman's own branches only.

Rolling back a task moves the objective's integration branch to where it was just
before that task was accepted, so everything accepted on top of it goes too. Those
tasks are reopened, their old task branches retired (or the undone work would come
straight back), and the memory they left behind removed. Where the work already
reached one of your branches, Foreman does not touch it; it tells you the command.

The previous position is kept under ``refs/foreman/rollback/``, so a rollback can
itself be undone with git.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from foreman.domain.base import TaskId
from foreman.domain.run import RunStatus, TaskRun
from foreman.domain.task import Task, TaskStatus
from foreman.persistence.session import Session

_BUSY = (
    TaskStatus.RUNNING,
    TaskStatus.VERIFYING,
    TaskStatus.AWAITING_APPROVAL,
)
_UNACCEPTED_WRITING = (TaskStatus.REVIEWING, TaskStatus.REWORK)


@dataclass(frozen=True)
class Accepted:
    """Where an accepted task started from and what it left."""

    task: Task
    run: TaskRun
    base: str
    head: str


@dataclass(frozen=True)
class RollbackPlan:
    target: Task
    to_commit: str
    """The integration branch goes back to this commit."""
    from_commit: str
    reopen: tuple[Task, ...]
    """The target and every finished task that was built on it."""
    your_branches: tuple[str, ...]
    """Your own branches that already contain the work. Foreman never changes them."""

    def revert_commands(self) -> list[str]:
        span = f"{self.to_commit[:12]}..{self.from_commit[:12]}"
        return [
            f"git switch {branch}; git revert --no-edit {span}" for branch in self.your_branches
        ]


def accepted_work(session: Session, task: Task) -> Accepted | None:
    """The run whose work was accepted for a finished task."""
    if task.status is not TaskStatus.DONE:
        return None
    for run in reversed(session.runs(task.id)):
        if run.status is not RunStatus.SUCCEEDED:
            continue
        diff = session.evidence(run.id).diff
        if diff is not None:
            return Accepted(task, run, diff.base_commit, diff.head_commit)
    return None


def blockers(tasks: Sequence[Task]) -> list[str]:
    """Work in progress that a rollback would pull the ground from under."""
    found = []
    for task in tasks:
        if task.status in _BUSY or (task.writes_files and task.status in _UNACCEPTED_WRITING):
            found.append(f"'{task.title}' is {task.status}; finish or cancel it first")
    return found


def dependents(tasks: Sequence[Task], roots: set[TaskId]) -> set[TaskId]:
    """``roots`` and every task that waits on one of them, directly or not."""
    reached = set(roots)
    changed = True
    while changed:
        changed = False
        for task in tasks:
            if task.id not in reached and any(d in reached for d in task.depends_on):
                reached.add(task.id)
                changed = True
    return reached
