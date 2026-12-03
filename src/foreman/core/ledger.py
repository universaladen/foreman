"""Record changes and their events together, inside the caller's transaction."""

from pydantic import JsonValue

from foreman.core.graph import promotions
from foreman.domain.base import ObjectiveId
from foreman.domain.events import Event
from foreman.domain.run import TaskRun
from foreman.domain.task import Task
from foreman.persistence.session import Session


def emit(
    session: Session,
    event_type: str,
    task: Task,
    run: TaskRun | None = None,
    /,
    **payload: JsonValue,
) -> None:
    session.record(
        Event(
            type=event_type,
            project_id=task.project_id,
            task_id=task.id,
            run_id=run.id if run else None,
            payload=payload,
        )
    )


def change_task(session: Session, before: Task, after: Task) -> None:
    """Save a new state, log it, and update the tasks that were waiting on it."""
    _save(session, before, after)
    settle(session, after.objective_id)


def settle(session: Session, objective_id: ObjectiveId) -> None:
    """Move pending tasks whose dependencies now decide their state."""
    siblings = session.tasks(objective_id)
    for promoted in promotions(siblings):
        previous = next(task for task in siblings if task.id == promoted.id)
        _save(session, previous, promoted)


def _save(session: Session, before: Task, after: Task) -> None:
    session.save_task(after)
    emit(
        session,
        "task.status_changed",
        after,
        **{"from": before.status.value, "to": after.status.value, "detail": after.status_detail},
    )


def finish_run(session: Session, task: Task, run: TaskRun) -> None:
    session.save_run(run)
    emit(
        session,
        "run.finished",
        task,
        run,
        status=run.status.value,
        failure=run.failure.category.value if run.failure else None,
    )
