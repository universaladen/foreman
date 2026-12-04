"""Run startable tasks through engines, within the concurrency limits.

Each task goes to the first engine in its preference order that its project
allows and that is still working. An engine that is merely busy is waited for,
so work does not drift to a less preferred provider.
"""

import asyncio
import logging
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

from foreman.core.executor import Executor
from foreman.core.orchestrator import Orchestrator
from foreman.core.routing import ListRouter, RoutePlan, Router
from foreman.domain.base import ObjectiveId, TaskId
from foreman.domain.errors import FailureCategory, ForemanError
from foreman.domain.task import Task

log = logging.getLogger(__name__)

# Failures that would hit the next task too. The first two concern the whole
# account; an unavailable model says nothing about the backend's other models.
_PAUSES_BACKEND = frozenset({FailureCategory.AUTHENTICATION, FailureCategory.RATE_LIMITED})
_PAUSES_MODEL = frozenset({FailureCategory.UNAVAILABLE})


@dataclass(frozen=True)
class _Job:
    task: Task
    executor: Executor


@dataclass(frozen=True)
class Choice:
    executor: Executor | None
    reason: str
    has_fallback: bool = False


class Scheduler:
    def __init__(self, orchestrator: Orchestrator, engines: Router | Sequence[Executor]) -> None:
        self._orchestrator = orchestrator
        self._router: Router = ListRouter(engines) if isinstance(engines, Sequence) else engines
        self.paused: dict[str, str] = {}
        """Backends or models no longer used in this session, with the reason."""
        self.refused: dict[TaskId, str] = {}
        """Tasks that could not start, with the reason."""
        self.waiting: dict[TaskId, str] = {}
        """Startable tasks that no engine can take, with the reason."""

    def choose(self, task: Task) -> Choice:
        """The engine that should attempt ``task`` now, and why."""
        plan: RoutePlan = self._router.plan(task)
        skipped = [f"{preference}: {why}" for preference, why in plan.unusable]
        usable: list[Executor] = []
        for executor in plan.executors:
            pause = self.paused.get(executor.backend_id) or self.paused.get(executor.label)
            if pause:
                skipped.append(f"{executor.label}: stopped ({pause})")
            elif not self._orchestrator.permits(task, executor.backend_id):
                skipped.append(f"{executor.label}: the project does not allow it")
            else:
                usable.append(executor)
        if not usable:
            return Choice(None, "; ".join(skipped) or "no engine is configured for this task")
        chosen = usable[0]
        reason = f"{chosen.label} is the first usable preference for agent '{task.agent}'"
        if skipped:
            reason += f" (passed over {'; '.join(skipped)})"
        others = any(e.backend_id != chosen.backend_id for e in usable)
        return Choice(chosen, reason, others)

    async def run_until_idle(
        self, only: TaskId | None = None, objective: ObjectiveId | None = None
    ) -> list[Task]:
        """Recover, then attempt tasks until none can proceed without the user.

        ``only`` limits the work to one task, ``objective`` to one objective.
        Returns the task as it stood after each attempt.
        """
        await self._orchestrator.recover()
        active: dict[asyncio.Task[Task], _Job] = {}
        finished: list[Task] = []
        try:
            while True:
                self._launch(active, only, objective)
                if not active:
                    return finished
                done, _ = await asyncio.wait(active, return_when=asyncio.FIRST_COMPLETED)
                for running in done:
                    job = active.pop(running)
                    try:
                        task = running.result()
                    except ForemanError as error:
                        # Do not spin on a task that cannot start (locked, bad workspace).
                        log.warning("could not run %s: %s", job.task.id, error)
                        self.refused[job.task.id] = str(error)
                        continue
                    finished.append(task)
                    self._note_failure(task, job.executor)
        finally:
            for running in active:
                running.cancel()
            if active:
                await asyncio.gather(*active, return_exceptions=True)

    def _note_failure(self, task: Task, executor: Executor) -> None:
        failure = self._orchestrator.last_failure(task.id)
        if failure is None:
            return
        reason = f"{failure.category}: {failure.message}"
        if failure.category in _PAUSES_BACKEND:
            self.paused[executor.backend_id] = reason
        elif failure.category in _PAUSES_MODEL:
            self.paused[executor.label] = reason

    def _launch(
        self,
        active: dict[asyncio.Task[Task], _Job],
        only: TaskId | None,
        objective: ObjectiveId | None,
    ) -> None:
        limit = self._orchestrator.limits.max_parallel_runs
        running = {job.task.id for job in active.values()}
        sessions = Counter(job.executor.backend_id for job in active.values())
        # One writing task per objective, counting those not yet claimed.
        writing: set[ObjectiveId] = {
            job.task.objective_id for job in active.values() if job.task.writes_files
        }
        for task in self._orchestrator.startable():
            if (only and task.id != only) or task.id in running or task.id in self.refused:
                continue
            if objective and task.objective_id != objective:
                continue
            choice = self.choose(task)
            executor = choice.executor
            if executor is None:
                self.waiting[task.id] = choice.reason
                continue
            self.waiting.pop(task.id, None)
            if (
                len(active) >= limit
                or sessions[executor.backend_id] >= executor.max_sessions
                or (task.writes_files and task.objective_id in writing)
            ):
                continue
            attempt = asyncio.create_task(
                self._orchestrator.run_attempt(
                    task.id, executor, reason=choice.reason, has_fallback=choice.has_fallback
                )
            )
            active[attempt] = _Job(task, executor)
            sessions[executor.backend_id] += 1
            if task.writes_files:
                writing.add(task.objective_id)
