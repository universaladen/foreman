"""Helpers for orchestration tests. Test doubles live here and nowhere in the app."""

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import Any

from conftest import CHECK_VALUE
from foreman.core.executor import Assignment, ExecutionResult
from foreman.core.plan import PlanSpec
from foreman.domain.base import ProjectId
from foreman.domain.task import Task
from foreman.service.app import Foreman, ObjectiveBoard


def task_spec(key: str = "change", **overrides: Any) -> dict[str, Any]:
    spec: dict[str, Any] = {
        "key": key,
        "title": f"Task {key}",
        "description": f"Do {key}",
        "writes": True,
        "scope": ["app.py"],
        "check": [{"description": "value is 2", "run": list(CHECK_VALUE)}],
    }
    return {**spec, **overrides}


def read_only_spec(key: str = "look", **overrides: Any) -> dict[str, Any]:
    return task_spec(
        key,
        writes=False,
        scope=[],
        check=[{"description": "you agree", "manual": True}],
        **overrides,
    )


def allow(app: Foreman, project_id: str, backend: str) -> None:
    """Give consent directly, including to stand-ins the service does not offer."""
    with app._database.transaction() as session:
        project = session.project(ProjectId(project_id))
        enabled = tuple(sorted({*project.enabled_backends, backend}))
        session.save_project(project.evolve(enabled_backends=enabled))


def load(app: Foreman, repo: Path, *specs: dict[str, Any]) -> ObjectiveBoard:
    project = next(iter(app.projects()), None) or app.add_project(repo)
    allow(app, project.id, ScriptedExecutor.backend_id)
    plan = PlanSpec.model_validate({"objective": "Improve the app", "task": list(specs)})
    return app.create_objective(project.id, plan, approve_commands=True)


def tasks_by_title(app: Foreman) -> dict[str, Task]:
    return {task.title: task for board in app.boards() for task in board.tasks}


def set_value(folder: Path, value: int) -> None:
    (folder / "app.py").write_text(f"VALUE = {value}\n", encoding="utf-8")


Action = Callable[[Assignment], None]


class ScriptedExecutor:
    """Performs a scripted action in the worktree, standing in for a real engine."""

    backend_id = "scripted"

    def __init__(
        self,
        action: Action | None = None,
        *,
        delay: float = 0,
        max_sessions: int = 8,
        summary: str = "",
    ) -> None:
        self.summary = summary
        self.summary_for: Callable[[Assignment], str] | None = None
        self.action = action or (lambda assignment: set_value(assignment.workspace, 2))
        self.delay = delay
        self.max_sessions = max_sessions
        self.assignments: list[Assignment] = []
        self.seen: list[str] = []
        self.running = 0
        self.most_running = 0

    @property
    def label(self) -> str:
        return self.backend_id

    def accepts(self, task: Task) -> bool:
        return task.agent == "coding"

    async def execute(self, assignment: Assignment) -> ExecutionResult:
        self.assignments.append(assignment)
        self.seen.append(assignment.task.title)
        self.running += 1
        self.most_running = max(self.most_running, self.running)
        try:
            await asyncio.sleep(self.delay)
            self.action(assignment)
        finally:
            self.running -= 1
        said = self.summary_for(assignment) if self.summary_for else self.summary
        return ExecutionResult(session_id="session-1", summary=said)
