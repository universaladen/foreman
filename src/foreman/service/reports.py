"""A report on one objective: what was done, by whom, at what cost, and what needs you."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import timedelta
from decimal import Decimal

from foreman.domain.base import MANUAL_BACKEND, ObjectiveId, TaskId
from foreman.domain.errors import NotFoundError
from foreman.domain.project import Objective, Project
from foreman.domain.task import CommandCheck, ManualCheck, SummaryCheck, Task, TaskStatus
from foreman.persistence.database import Database
from foreman.persistence.session import Session
from foreman.security.display import clean

SUMMARY_EXCERPT = 600


@dataclass(frozen=True)
class CheckLine:
    description: str
    state: str
    """``passed``, ``FAILED`` or ``not run``."""


@dataclass(frozen=True)
class TaskReport:
    task: Task
    engines: tuple[str, ...]
    attempts: int
    elapsed: timedelta
    input_tokens: int
    output_tokens: int
    unreported_attempts: int
    cost_usd: Decimal | None
    changed: tuple[str, ...]
    flagged: tuple[str, ...]
    """Changed files outside the task's scope, or tests it deleted."""
    checks: tuple[CheckLine, ...]
    review: str
    summary: str
    needs_you: str
    """What must happen next, from you; empty when nothing is waiting."""


@dataclass(frozen=True)
class ObjectiveReport:
    project: Project
    objective: Objective
    branch: str
    tasks: tuple[TaskReport, ...]

    @property
    def done(self) -> int:
        return sum(item.task.status is TaskStatus.DONE for item in self.tasks)

    @property
    def elapsed(self) -> timedelta:
        return sum((item.elapsed for item in self.tasks), timedelta())

    @property
    def input_tokens(self) -> int:
        return sum(item.input_tokens for item in self.tasks)

    @property
    def output_tokens(self) -> int:
        return sum(item.output_tokens for item in self.tasks)

    @property
    def cost_usd(self) -> Decimal | None:
        known = [item.cost_usd for item in self.tasks if item.cost_usd is not None]
        return sum(known, Decimal(0)) if known else None


def _next_step(task: Task, blockers: list[str]) -> str:
    match task.status:
        case TaskStatus.REVIEWING:
            other = [item for item in blockers if not item.startswith("awaiting review")]
            more = f" (still needed: {'; '.join(other)})" if other else ""
            return f"review it: foreman task review {task.id[:13]} --approve{more}"
        case TaskStatus.BLOCKED:
            return f"retry or cancel: foreman task retry {task.id[:13]}"
        case TaskStatus.AWAITING_APPROVAL:
            return "waiting for your approval"
        case _:
            return ""


class ReportService:
    def __init__(self, database: Database, blockers: Callable[[TaskId], list[str]]) -> None:
        self._database = database
        self._blockers = blockers

    def objective(
        self, reference: str | None, branch_for: Callable[[Objective], str]
    ) -> ObjectiveReport:
        """The report for an objective, or for the newest one."""
        with self._database.read() as session:
            if reference is None:
                objectives = session.objectives()
                if not objectives:
                    raise NotFoundError("there are no objectives yet")
                objective = objectives[-1]
            else:
                objective = session.objective(
                    ObjectiveId(session.resolve_id("objective", reference))
                )
            project = session.project(objective.project_id)
            tasks = tuple(self._task_report(session, task) for task in session.tasks(objective.id))
        # What still blocks a reviewable task needs its own read, so it waits for this one to close.
        tasks = tuple(
            replace(item, needs_you=_next_step(item.task, self._blockers(item.task.id)))
            if item.task.status is TaskStatus.REVIEWING
            else item
            for item in tasks
        )
        return ObjectiveReport(project, objective, branch_for(objective), tasks)

    def _task_report(self, session: Session, task: Task) -> TaskReport:
        runs = session.runs(task.id)
        automatic = [run for run in runs if run.backend_id != MANUAL_BACKEND]
        evidence = session.evidence(runs[-1].id) if runs else None
        engines = tuple(
            dict.fromkeys(
                f"{run.backend_id}:{run.model}" if run.model else run.backend_id
                for run in automatic
            )
        )
        elapsed = sum(
            (run.finished_at - run.started_at for run in runs if run.finished_at), timedelta()
        )
        costs = [
            r.usage.estimated_cost_usd for r in automatic if r.usage.estimated_cost_usd is not None
        ]
        lines = []
        for check in task.acceptance_checks:
            if isinstance(check, ManualCheck):
                verdict = evidence.sign_off(check.id) if evidence else None
                state = "not run" if verdict is None else "passed" if verdict.approved else "FAILED"
            else:
                result = evidence.check_result(check.id) if evidence else None
                state = "not run" if result is None else "passed" if result.passed else "FAILED"
            kind = (
                "command"
                if isinstance(check, CommandCheck)
                else "summary"
                if isinstance(check, SummaryCheck)
                else "you"
            )
            lines.append(CheckLine(f"{check.description} ({kind})", state))
        diff = evidence.diff if evidence else None
        review = "none yet"
        if evidence and evidence.reviews:
            last = evidence.reviews[-1]
            who = "you" if last.backend_id == MANUAL_BACKEND else last.reviewer_agent
            review = f"approved by {who}" if last.approved else f"rejected by {who}"
        return TaskReport(
            task=task,
            engines=engines,
            attempts=len(automatic),
            elapsed=elapsed,
            input_tokens=sum(r.usage.input_tokens or 0 for r in automatic),
            output_tokens=sum(r.usage.output_tokens or 0 for r in automatic),
            unreported_attempts=sum(r.usage.input_tokens is None for r in automatic),
            cost_usd=sum(costs, Decimal(0)) if costs else None,
            changed=diff.changed_paths if diff else (),
            flagged=diff.flagged_paths if diff else (),
            checks=tuple(lines),
            review=review,
            summary=(runs[-1].summary.strip()[:SUMMARY_EXCERPT] if runs else ""),
            needs_you=_next_step(task, []),
        )


def _duration(seconds: float) -> str:
    whole = round(seconds)
    minutes, secs = divmod(whole, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m {secs}s" if minutes else f"{secs}s"


def _tokens(item_in: int, item_out: int, unreported: int) -> str:
    text = f"{item_in:,} in / {item_out:,} out tokens"
    return text + (f" ({unreported} attempt(s) reported none)" if unreported else "")


def _task_section(number: int, item: TaskReport) -> list[str]:
    task = item.task
    lines = [f"### {number}. {task.title}", f"{task.status.value} | {task.agent} agent", ""]
    if item.attempts:
        engines = ", ".join(item.engines) or "by hand"
        spent = _duration(item.elapsed.total_seconds())
        tokens = _tokens(item.input_tokens, item.output_tokens, item.unreported_attempts)
        lines.append(f"- Work: {item.attempts} attempt(s) on {engines}; {spent}; {tokens}")
    if item.changed:
        lines.append(f"- Files changed: {', '.join(item.changed)}")
    elif task.writes_files and item.attempts:
        lines.append("- Files changed: none")
    if item.flagged:
        lines.append(f"- FLAGGED (outside scope or deleted tests): {', '.join(item.flagged)}")
    lines += [f"- Check [{line.state}]: {line.description}" for line in item.checks]
    lines.append(f"- Review: {item.review}")
    if item.summary:
        quoted = " ".join(line.strip() for line in item.summary.splitlines() if line.strip())
        lines.append(f"- The agent said: {quoted}")
    if item.needs_you:
        lines.append(f"- NEXT: {item.needs_you}")
    return lines


def markdown(value: ObjectiveReport) -> str:
    total = len(value.tasks)
    cost = f"${value.cost_usd:.4f} (estimated)" if value.cost_usd is not None else "not estimated"
    lines = [
        f"# {value.objective.text}",
        "",
        f"Project: {value.project.name} | {value.done} of {total} tasks done | "
        f"{_duration(value.elapsed.total_seconds())} of work",
        f"Tokens: {value.input_tokens:,} in / {value.output_tokens:,} out | Cost: {cost}",
        f"Accepted work is on branch: {value.branch}",
    ]
    waiting = [item for item in value.tasks if item.needs_you]
    if waiting:
        lines += ["", "## Needs you", ""]
        lines += [f"- {item.task.title}: {item.needs_you}" for item in waiting]
    elif value.done == total:
        lines += ["", f"Everything is done. To use it: git merge {value.branch}"]
    lines += ["", "## Tasks"]
    for number, item in enumerate(value.tasks, 1):
        lines += ["", *_task_section(number, item)]
    return clean("\n".join(lines)) + "\n"
