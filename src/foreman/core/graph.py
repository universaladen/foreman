"""Task dependencies. Pure functions."""

from collections.abc import Sequence
from graphlib import CycleError, TopologicalSorter

from foreman.core.state import transition
from foreman.domain.errors import PlanError
from foreman.domain.task import Task, TaskStatus


def validate_graph(tasks: Sequence[Task]) -> None:
    """Dependencies must stay within these tasks and contain no cycle."""
    by_id = {task.id: task for task in tasks}
    if len(by_id) != len(tasks):
        raise PlanError("two tasks share an id")
    for task in tasks:
        if missing := [dependency for dependency in task.depends_on if dependency not in by_id]:
            raise PlanError(f"'{task.title}' depends on unknown task {missing[0]}")
    try:
        TopologicalSorter({task.id: task.depends_on for task in tasks}).prepare()
    except CycleError as error:
        titles = " -> ".join(by_id[task_id].title for task_id in error.args[1])
        raise PlanError(f"tasks depend on each other in a circle: {titles}") from None


def promotions(tasks: Sequence[Task]) -> list[Task]:
    """Pending tasks of one objective whose state their dependencies now decide."""
    by_id = {task.id: task for task in tasks}
    changed = []
    for task in tasks:
        if task.status is not TaskStatus.PENDING:
            continue
        dependencies = [by_id[dependency] for dependency in task.depends_on]
        dead = [d for d in dependencies if d.status in (TaskStatus.CANCELLED, TaskStatus.FAILED)]
        if dead:
            reason = f"depends on '{dead[0].title}', which was {dead[0].status}"
            changed.append(transition(task, TaskStatus.BLOCKED, reason))
        elif all(d.status is TaskStatus.DONE for d in dependencies):
            changed.append(transition(task, TaskStatus.READY))
    return changed
