"""The central authority over tasks: every change of state goes through here.

Each command holds the task's lock while it works, so two processes never act on
one task at once, and a task left active with a free lock was interrupted.
"""

import asyncio
import logging
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path

from foreman.config.settings import LimitSettings, MemorySettings
from foreman.core import approvals, memory, rollback, state
from foreman.core.agents import AgentRegistry
from foreman.core.executor import Assignment, ExecutionResult, Executor
from foreman.core.feedback import feedback_from
from foreman.core.ledger import change_task, emit, finish_run, settle
from foreman.core.plan import PlanSpec, build_tasks
from foreman.core.reporting import RunReporter
from foreman.core.verifier import Verifier
from foreman.domain.base import (
    MANUAL_BACKEND,
    USER_ACTOR,
    ApprovalId,
    CheckId,
    ProjectId,
    TaskId,
    utc_now,
)
from foreman.domain.errors import (
    AuthenticationError,
    BackendError,
    ConflictError,
    FailureCategory,
    ForemanError,
    NotFoundError,
    WorkspaceError,
)
from foreman.domain.events import Event
from foreman.domain.evidence import DiffReport, ReviewResult, SignOff
from foreman.domain.memory import MemoryEntry, MemoryHit, MemoryKind
from foreman.domain.project import Objective
from foreman.domain.run import SUMMARY_LIMIT, FailureInfo, RunStatus, TaskRun, Usage
from foreman.domain.safety import ApprovalStatus, AutonomyLevel
from foreman.domain.task import CommandCheck, ManualCheck, Task, TaskStatus
from foreman.persistence.database import Database
from foreman.persistence.session import Session
from foreman.security.redaction import Redactor
from foreman.tools import privileges
from foreman.tools.locks import exclusive_lock, first_free_lock
from foreman.tools.process import ProcessRunner
from foreman.workspace.worktrees import Workspace, Worktrees

log = logging.getLogger(__name__)

_ACTIVE = (
    TaskStatus.RUNNING,
    TaskStatus.VERIFYING,
    TaskStatus.REVIEWING,
    TaskStatus.AWAITING_APPROVAL,
)
_CANCEL_POLL_SECONDS = 0.2
_CONTEXT_TASKS = 6
_NOT_THE_TASKS_FAULT = frozenset({FailureCategory.RATE_LIMITED, FailureCategory.UNAVAILABLE})


class _CancelRequestedError(Exception):
    """The user asked, from any process, to stop the running attempt."""


class Orchestrator:
    def __init__(
        self,
        database: Database,
        worktrees: Worktrees,
        runner: ProcessRunner,
        redactor: Redactor,
        locks: Path,
        limits: LimitSettings,
        agents: AgentRegistry,
        memory_settings: MemorySettings = MemorySettings(),  # noqa: B008 - immutable
        autonomy: AutonomyLevel = AutonomyLevel.SEMI_AUTONOMOUS,
        allow_elevated: bool = False,
    ) -> None:
        self._database = database
        self._worktrees = worktrees
        self._verifier = Verifier(database, worktrees, runner, agents, redactor)
        self._redactor = redactor
        self._locks = locks
        self.limits = limits
        self.agents = agents
        self._memory = memory_settings
        self.autonomy = autonomy
        self.allow_elevated = allow_elevated

    def configure(
        self,
        limits: LimitSettings,
        memory_settings: MemorySettings,
        autonomy: AutonomyLevel,
        allow_elevated: bool = False,
    ) -> None:
        """Use new limits, memory settings and autonomy from the next step on."""
        self.limits = limits
        self._memory = memory_settings
        self.autonomy = autonomy
        self.allow_elevated = allow_elevated

    def _check_rights(self) -> None:
        """Nothing Foreman starts should hold administrator rights by accident."""
        if not self.allow_elevated and privileges.is_elevated():
            raise ConflictError(
                "Foreman has administrator rights, so engines and checks would have them too. "
                "Start it normally, or set [safety] allow_elevated = true if you mean it"
            )

    # Reading

    def _load(self, task_id: TaskId) -> tuple[Task, Path]:
        with self._database.read() as session:
            task = session.task(task_id)
            project = session.project(task.project_id)
        return task, Path(project.root_path)

    def _latest_run(self, session: Session, task: Task) -> TaskRun:
        run = session.latest_run(task.id)
        if run is None:
            raise ConflictError(f"'{task.title}' has not been attempted")
        return run

    @staticmethod
    def _writer_ahead(session: Session, task: Task) -> Task | None:
        """Another writing task whose changes are neither accepted nor abandoned."""
        if not task.writes_files:
            return None
        return next(
            (
                other
                for other in session.tasks(task.objective_id)
                if other.id != task.id
                and other.writes_files
                and other.status in state.OCCUPIES_WRITER_SLOT
            ),
            None,
        )

    def startable(self) -> list[Task]:
        """Tasks that could begin an attempt now, in plan order."""
        with self._database.read() as session:
            return [
                task
                for task in session.tasks()
                if task.status in state.STARTABLE and self._writer_ahead(session, task) is None
            ]

    def permits(self, task: Task, backend_id: str) -> bool:
        """Whether the task's project may send content to this backend."""
        with self._database.read() as session:
            return backend_id in session.project(task.project_id).enabled_backends

    # Helpers

    @contextmanager
    def _locked(self, task_id: TaskId) -> Iterator[None]:
        with exclusive_lock(self._locks, task_id):
            yield

    def _safe(self, text: object) -> str:
        return self._redactor.redact_text(str(text))

    def _require(self, task: Task, *statuses: TaskStatus) -> None:
        if task.status not in statuses:
            expected = " or ".join(statuses)
            raise ConflictError(f"'{task.title}' is {task.status}; this needs it to be {expected}")

    def _move(self, task_id: TaskId, target: TaskStatus, detail: str = "") -> Task:
        with self._database.transaction() as session:
            task = session.task(task_id)
            moved = state.transition(task, target, self._safe(detail))
            change_task(session, task, moved)
        return moved

    def _fail_attempt(self, task_id: TaskId, detail: str) -> Task:
        with self._database.transaction() as session:
            task = session.task(task_id)
            moved = state.fail_attempt(task, self._safe(detail))
            change_task(session, task, moved)
        return moved

    # Objectives

    def add_objective(
        self, project_id: ProjectId, plan: PlanSpec, *, approve_commands: bool = False
    ) -> tuple[Objective, tuple[Task, ...]]:
        """Create the objective. ``approve_commands`` records that you were shown the plan's
        commands and allow them; otherwise you are asked when each is first needed."""
        with self._database.transaction() as session:
            project = session.project(project_id)
            objective = Objective(project_id=project.id, text=plan.objective)
            tasks = build_tasks(
                plan, project.id, objective.id, self.limits.task_max_attempts, self.agents
            )
            session.add_objective(objective)
            session.record(
                Event(
                    type="objective.created",
                    project_id=project.id,
                    payload={"objective_id": objective.id, "tasks": len(tasks)},
                )
            )
            for position, task in enumerate(tasks):
                session.add_task(task, position)
                emit(session, "task.created", task, title=task.title, agent=task.agent)
            if approve_commands:
                self._approve_plan(session, tasks)
            settle(session, objective.id)
            return objective, tuple(session.tasks(objective.id))

    @staticmethod
    def _approve_plan(session: Session, tasks: tuple[Task, ...]) -> None:
        for task in tasks:
            for check in task.acceptance_checks:
                if not isinstance(check, CommandCheck):
                    continue
                if granted := approvals.grant(session, task.project_id, check.argv):
                    emit(session, "approval.granted", task, summary=granted.summary)

    # Attempts

    def _begin(
        self, task_id: TaskId, *, agent: str, backend_id: str, reason: str
    ) -> tuple[TaskRun, Workspace]:
        """Prepare a worktree and claim the task. The caller holds the task lock."""
        task, repo = self._load(task_id)
        self._require(task, *state.STARTABLE)
        if backend_id != MANUAL_BACKEND and not self.permits(task, backend_id):
            raise ConflictError(
                f"this project does not allow {backend_id} to receive its content; "
                f"to allow it: foreman project allow PROJECT {backend_id}"
            )
        if backend_id != MANUAL_BACKEND:
            self._check_rights()
            self._check_agent(task)
        with self._database.read() as session:
            self._check_writer_slot(session, task)
        try:
            workspace = self._worktrees.prepare(repo, task)
        except WorkspaceError as error:
            self._move(task_id, TaskStatus.BLOCKED, f"could not prepare a workspace: {error}")
            raise
        with self._database.transaction() as session:
            task = session.task(task_id)
            # Checked again: another task may have claimed the slot meanwhile.
            self._check_writer_slot(session, task)
            started = state.start(task)
            run = TaskRun(
                task_id=task.id,
                attempt=started.attempts,
                agent=agent,
                backend_id=backend_id,
                selection_reason=reason,
            )
            session.add_run(run)
            change_task(session, task, started)
            emit(
                session,
                "run.started",
                started,
                run,
                backend=backend_id,
                agent=agent,
                attempt=run.attempt,
                reason=reason,
            )
        return run, workspace

    def _check_agent(self, task: Task) -> None:
        """An engine may only do what the task's agent is allowed to do."""
        agent = self.agents.find(task.agent)
        if agent is None:
            raise ConflictError(f"agent '{task.agent}' is not defined; see: foreman agent list")
        if not agent.enabled:
            raise ConflictError(f"agent '{task.agent}' is disabled")
        if task.writes_files and not agent.can_write:
            raise ConflictError(f"agent '{task.agent}' cannot change files")

    def _check_writer_slot(self, session: Session, task: Task) -> None:
        if ahead := self._writer_ahead(session, task):
            raise ConflictError(
                f"'{ahead.title}' has changes that are not accepted yet; finish or cancel it first"
            )

    def _submit(self, task_id: TaskId, **details: object) -> None:
        """Close a successful run and move to verification, atomically."""
        with self._database.transaction() as session:
            task = session.task(task_id)
            run = self._latest_run(session, task)
            finished = run.evolve(status=RunStatus.SUCCEEDED, finished_at=utc_now(), **details)
            finish_run(session, task, finished)
            change_task(session, task, state.transition(task, TaskStatus.VERIFYING))

    def start_manual(self, task_id: TaskId) -> tuple[TaskRun, Workspace]:
        """Begin an attempt that the user carries out in the returned worktree."""
        with self._locked(task_id):
            return self._begin(
                task_id,
                agent=USER_ACTOR,
                backend_id=MANUAL_BACKEND,
                reason="you chose to do this task by hand",
            )

    async def submit_manual(self, task_id: TaskId) -> Task:
        """Verify hand-done work. Also resumes an interrupted verification."""
        with self._locked(task_id):
            task, repo = self._load(task_id)
            self._require(task, TaskStatus.RUNNING, TaskStatus.VERIFYING)
            if task.status is TaskStatus.RUNNING:
                with self._database.read() as session:
                    run = self._latest_run(session, task)
                if run.backend_id != MANUAL_BACKEND:
                    raise ConflictError(f"'{task.title}' is being run by {run.backend_id}")
                # Fail early, leaving the task running, if the worktree is unusable.
                self._worktrees.open(repo, task)
                self._submit(task_id)
            return await self._verify(task_id)

    def _assignment(self, task_id: TaskId, executor: Executor, reason: str) -> Assignment:
        """Begin an attempt and gather what the executor needs to know."""
        with self._database.read() as session:
            task = session.task(task_id)
            objective = session.objective(task.objective_id).text
            earlier = session.runs(task_id)
            evidence = session.evidence(earlier[-1].id) if earlier else None
            context = self._dependency_context(session, task)
            recalled = self._recall(session, task, earlier)
        feedback = feedback_from(task, earlier[-1], evidence) if evidence else ()
        previous = next(
            (
                run.session_id
                for run in reversed(earlier)
                if run.backend_id == executor.backend_id
                and run.session_id
                # Nothing to build on if the model never answered; start afresh.
                and run.usage.output_tokens != 0
                # A session that overflowed would only overflow again.
                and not (run.failure and run.failure.category is FailureCategory.CONTEXT_TOO_LARGE)
            ),
            None,
        )
        run, workspace = self._begin(
            task_id, agent=task.agent, backend_id=executor.backend_id, reason=reason
        )
        task, _ = self._load(task_id)
        if recalled:
            with self._database.transaction() as session:
                emit(
                    session,
                    "memory.recalled",
                    task,
                    run,
                    entries=[hit.entry.id for hit in recalled],
                    titles=[hit.entry.title for hit in recalled],
                )
        return Assignment(
            task,
            run,
            workspace.path,
            objective=objective,
            feedback=feedback,
            previous_session=previous,
            report=RunReporter(self._database, self._redactor, task_id),
            agent=self.agents.find(task.agent),
            context=context,
            memory=memory.for_prompt(recalled),
        )

    def _recall(self, session: Session, task: Task, earlier: list[TaskRun]) -> list[MemoryHit]:
        """Project notes that match this task, within the size budget."""
        if not self._memory.enabled:
            return []
        return memory.recall(
            session,
            task.project_id,
            f"{task.title} {task.description}",
            budget_chars=self._memory.budget_chars,
            max_entries=self._memory.max_entries,
            exclude_runs={run.id for run in earlier},
        )

    @staticmethod
    def _dependency_context(session: Session, task: Task) -> tuple[tuple[str, str], ...]:
        """What the tasks this one waits for reported, so work builds on it."""
        found = []
        for dependency_id in task.depends_on[:_CONTEXT_TASKS]:
            dependency = session.task(dependency_id)
            summaries = [
                run.summary
                for run in reversed(session.runs(dependency_id))
                if run.status is RunStatus.SUCCEEDED and run.summary.strip()
            ]
            if summaries:
                found.append((dependency.title, summaries[0]))
        return tuple(found)

    def _cancel_flag(self, task_id: TaskId) -> Path:
        return self._locks / f"{task_id}.cancel"

    def _time_allowed(self, assignment: Assignment) -> float:
        """Seconds for one attempt: the global limit, tightened by the agent's."""
        seconds = self.limits.run_timeout_minutes * 60
        agent = assignment.agent
        if agent is not None and agent.limits.timeout_seconds:
            seconds = min(seconds, agent.limits.timeout_seconds)
        return float(seconds)

    async def _supervise(self, executor: Executor, assignment: Assignment) -> ExecutionResult:
        """Run the executor, watching the time limit and requests to cancel."""
        flag = self._cancel_flag(assignment.task.id)
        job = asyncio.create_task(executor.execute(assignment))
        try:
            async with asyncio.timeout(self._time_allowed(assignment)):
                while not job.done() and not flag.exists():
                    await asyncio.wait({job}, timeout=_CANCEL_POLL_SECONDS)
            if flag.exists():
                raise _CancelRequestedError
            return job.result()
        finally:
            if not job.done():
                job.cancel()
                await asyncio.gather(job, return_exceptions=True)

    async def run_attempt(
        self,
        task_id: TaskId,
        executor: Executor,
        *,
        reason: str = "",
        has_fallback: bool = False,
    ) -> Task:
        """Have ``executor`` attempt a task, then verify the result.

        ``reason`` records why this engine was chosen. With ``has_fallback``, a
        sign-in failure sends the task to another engine instead of blocking it.
        """
        backend = executor.backend_id
        reason = reason or f"{executor.label} was requested"
        sessions = [f"{backend}-session-{n}" for n in range(executor.max_sessions)]
        busy = f"all {len(sessions)} {backend} session(s) are in use"
        with self._locked(task_id):
            with first_free_lock(self._locks, sessions, busy):
                self._cancel_flag(task_id).unlink(missing_ok=True)
                assignment = self._assignment(task_id, executor, reason)
                try:
                    result = await self._supervise(executor, assignment)
                except _CancelRequestedError:
                    return self._cancelled(task_id)
                except asyncio.CancelledError:
                    self._abandon(task_id, FailureCategory.INTERRUPTED, "Foreman was stopped")
                    raise
                except TimeoutError:
                    minutes = self.limits.run_timeout_minutes
                    return self._abandon(
                        task_id, FailureCategory.TIMEOUT, f"exceeded {minutes} minutes"
                    )
                except AuthenticationError as error:
                    # Trying this engine again cannot help until the user signs in.
                    return self._abandon(
                        task_id,
                        error.category,
                        str(error),
                        block=not has_fallback,
                        refund=has_fallback,
                    )
                except BackendError as error:
                    outage = error.category in _NOT_THE_TASKS_FAULT
                    return self._abandon(task_id, error.category, str(error), refund=outage)
                except Exception as error:
                    log.exception("executor %s crashed", backend)
                    return self._abandon(
                        task_id, FailureCategory.INTERNAL, f"{type(error).__name__}: {error}"
                    )
                # Keep what was reported during the run if the result says nothing new.
                reported: dict[str, object] = {}
                if result.session_id:
                    reported["session_id"] = result.session_id
                if result.usage != Usage():
                    reported["usage"] = result.usage
                if result.summary.strip():
                    reported["summary"] = self._safe(result.summary.strip())[:SUMMARY_LIMIT]
                self._submit(task_id, **reported)
            # The engine is finished; verification does not occupy one of its sessions.
            return await self._verify(task_id)

    def last_failure(self, task_id: TaskId) -> FailureInfo | None:
        with self._database.read() as session:
            run = session.latest_run(task_id)
        return run.failure if run else None

    def _abandon(
        self,
        task_id: TaskId,
        category: FailureCategory,
        message: str,
        *,
        block: bool = False,
        refund: bool = False,
    ) -> Task:
        """End the running attempt as failed. The caller holds the task lock."""
        message = self._safe(message) or category.value
        with self._database.transaction() as session:
            task = session.task(task_id)
            run = self._latest_run(session, task)
            failed = run.evolve(
                status=RunStatus.FAILED,
                finished_at=utc_now(),
                failure=FailureInfo(category=category, message=message),
            )
            finish_run(session, task, failed)
            detail = f"{category.value}: {message}"
            allowance = state.refund_attempt(task) if refund else task
            moved = (
                state.transition(task, TaskStatus.BLOCKED, detail)
                if block
                else state.fail_attempt(allowance, detail)
            )
            change_task(session, task, moved)
        return moved

    # Verification and acceptance

    async def _verify(self, task_id: TaskId) -> Task:
        task, repo = self._load(task_id)
        with self._database.read() as session:
            run = self._latest_run(session, task)
        try:
            if any(isinstance(check, CommandCheck) for check in task.acceptance_checks):
                self._check_rights()
            agent = self.agents.find(task.agent)
            await self._verifier.gather(
                repo, task, run, agent.writable_paths if agent is not None else (), self.autonomy
            )
        except approvals.ApprovalNeededError as needed:
            return self._move(
                task_id,
                TaskStatus.AWAITING_APPROVAL,
                self._safe(f"waiting for you to allow: {needed}"),
            )
        except (WorkspaceError, ConflictError) as error:
            return self._move(task_id, TaskStatus.BLOCKED, f"could not verify: {error}")

        with self._database.read() as session:
            evidence = session.evidence(run.id)
        failed = [
            check.description
            for check in task.acceptance_checks
            if not isinstance(check, ManualCheck)
            and not ((result := evidence.check_result(check.id)) and result.passed)
        ]
        if failed:
            return self._fail_attempt(task_id, "checks failed: " + "; ".join(failed))
        return self._move(task_id, TaskStatus.REVIEWING)

    def blockers(self, task_id: TaskId) -> list[str]:
        """What a task awaiting review still needs."""
        with self._database.read() as session:
            task = session.task(task_id)
            run = self._latest_run(session, task)
            return state.completion_blockers(task, run, session.evidence(run.id))

    def _finish(self, task_id: TaskId) -> list[str]:
        """Accept the work if nothing blocks it. The caller holds the task lock."""
        if blockers := self.blockers(task_id):
            return blockers
        task, repo = self._load(task_id)
        with self._database.read() as session:
            run = self._latest_run(session, task)
            report = session.evidence(run.id).diff
        assert report is not None  # noqa: S101 - a missing report is a blocker
        if task.writes_files and not self._worktrees.integrate(repo, task, report.head_commit):
            reason = "other work was accepted after this was verified; run it again"
            self._fail_attempt(task_id, reason)
            return [reason]
        with self._database.transaction() as session:
            task = session.task(task_id)
            done = state.complete(task, run, session.evidence(run.id))
            change_task(session, task, done)
            if task.writes_files:
                emit(session, "task.integrated", done, run, commit=report.head_commit)
            self._remember(session, done, run, report)
        self._worktrees.remove(repo, done)
        return []

    def _remember(self, session: Session, task: Task, run: TaskRun, report: DiffReport) -> None:
        """Keep a note of accepted work, in the same transaction that accepts it."""
        if not self._memory.enabled:
            return
        objective = session.objective(task.objective_id)
        note = memory.note_for_accepted_task(task, run, report, objective.text)
        session.add_memory(self._scrub(note))
        tasks = session.tasks(objective.id)
        if all(item.status is TaskStatus.DONE for item in tasks):
            session.add_memory(self._scrub(memory.note_for_finished_objective(objective, tasks)))

    def _scrub(self, entry: MemoryEntry) -> MemoryEntry:
        """Remove recognised secrets before anything is stored for later."""
        return entry.evolve(title=self._safe(entry.title), body=self._safe(entry.body))

    def review(
        self,
        task_id: TaskId,
        *,
        approved: bool,
        findings: tuple[str, ...] = (),
        accept_flagged: bool = False,
    ) -> list[str]:
        """Record your review. Returns what still blocks completion."""
        findings = tuple(self._safe(finding) for finding in findings)
        if not approved and not any(finding.strip() for finding in findings):
            raise ConflictError("say why you are rejecting the changes")
        with self._locked(task_id):
            with self._database.transaction() as session:
                task = session.task(task_id)
                self._require(task, TaskStatus.REVIEWING)
                run = self._latest_run(session, task)
                session.add_evidence(
                    ReviewResult(
                        run_id=run.id,
                        reviewer_agent=USER_ACTOR,
                        backend_id=MANUAL_BACKEND,
                        approved=approved,
                        findings=findings,
                        accepts_flagged_changes=accept_flagged,
                    )
                )
                emit(session, "review.recorded", task, run, approved=approved)
            if not approved:
                reason = "you rejected the changes: " + "; ".join(findings)
                self._fail_attempt(task_id, reason)
                return [reason]
            return self._finish(task_id)

    def sign_off(
        self, task_id: TaskId, check_id: CheckId, *, approved: bool, note: str = ""
    ) -> list[str]:
        """Record your verdict on a manual check. Returns what still blocks completion."""
        with self._locked(task_id):
            with self._database.transaction() as session:
                task = session.task(task_id)
                self._require(task, TaskStatus.REVIEWING)
                check = next(
                    (
                        c
                        for c in task.acceptance_checks
                        if c.id == check_id and isinstance(c, ManualCheck)
                    ),
                    None,
                )
                if check is None:
                    raise NotFoundError(f"'{task.title}' has no manual check {check_id}")
                run = self._latest_run(session, task)
                session.add_evidence(
                    SignOff(
                        run_id=run.id, check_id=check.id, approved=approved, note=self._safe(note)
                    )
                )
                emit(
                    session,
                    "signoff.recorded",
                    task,
                    run,
                    check_id=check.id,
                    approved=approved,
                )
                reviewed = any(r.approved for r in session.evidence(run.id).reviews)
            if not approved:
                reason = f"you rejected: {check.description}"
                self._fail_attempt(task_id, reason)
                return [reason]
            # Accept only once a review exists too; otherwise just report what is left.
            return self._finish(task_id) if reviewed else self.blockers(task_id)

    # User control and recovery

    def cancel(self, task_id: TaskId) -> Task:
        """Abandon a task.

        If an engine is working on it, ask the process doing so to stop: the task
        returned is then still running and is cancelled moments later.
        """
        try:
            with self._locked(task_id):
                return self._cancelled(task_id)
        except ConflictError:
            with self._database.transaction() as session:
                task = session.task(task_id)
                run = session.latest_run(task_id)
                engine = run is not None and run.backend_id != MANUAL_BACKEND
                if task.status is not TaskStatus.RUNNING or not engine:
                    raise
                self._cancel_flag(task_id).touch()
                emit(session, "task.cancel_requested", task, run)
            return task

    async def decide(self, approval_id: ApprovalId, *, approved: bool) -> Task | None:
        """Answer an approval request, and carry on with any task that can now continue.

        Returns the task the question was about, as it stands afterwards.
        """
        with self._database.transaction() as session:
            approval = session.approval(approval_id)
            if approval.status is not ApprovalStatus.PENDING:
                raise ConflictError(f"that request was already {approval.status}")
            status = ApprovalStatus.APPROVED if approved else ApprovalStatus.DENIED
            session.save_approval(approval.evolve(status=status, decided_at=utc_now()))
            if approval.task_id is not None:
                task = session.task(approval.task_id)
                emit(session, "approval.decided", task, approved=approved, summary=approval.summary)
        if approval.task_id is None:
            return None
        if not approved:
            self._refused(approval.task_id, approval.summary)
        else:
            await self.release()
        return self._load(approval.task_id)[0]

    def revoke(self, approval_id: ApprovalId) -> None:
        """Withdraw an approval: the command asks again next time."""
        with self._database.transaction() as session:
            approval = session.approval(approval_id)
            if approval.status is not ApprovalStatus.APPROVED:
                raise ConflictError("only an approval that was given can be withdrawn")
            session.save_approval(approval.evolve(status=ApprovalStatus.REVOKED))
            session.record(
                Event(
                    type="approval.revoked",
                    project_id=approval.project_id,
                    payload={"summary": approval.summary},
                )
            )

    def _refused(self, task_id: TaskId, summary: str) -> None:
        with self._locked(task_id), self._database.transaction() as session:
            task = session.task(task_id)
            if task.status is not TaskStatus.AWAITING_APPROVAL:
                return
            self._close_requests(session, task)
            blocked = state.transition(task, TaskStatus.BLOCKED, f"you refused to {summary}")
            change_task(session, task, blocked)

    @staticmethod
    def _close_requests(session: Session, task: Task) -> None:
        for item in session.approvals(project_id=task.project_id, status=ApprovalStatus.PENDING):
            if item.task_id == task.id:
                session.save_approval(
                    item.evolve(status=ApprovalStatus.DENIED, decided_at=utc_now())
                )

    async def release(self) -> list[Task]:
        """Continue the tasks waiting for approval whose commands are now all allowed."""
        with self._database.read() as session:
            waiting = [t.id for t in session.tasks() if t.status is TaskStatus.AWAITING_APPROVAL]
        released = []
        for task_id in waiting:
            try:
                with self._locked(task_id):
                    if self._resume_if_allowed(task_id):
                        released.append(await self._verify(task_id))
            except ForemanError as error:
                log.info("not resuming %s: %s", task_id, error)
        return released

    def _resume_if_allowed(self, task_id: TaskId) -> bool:
        with self._database.transaction() as session:
            task = session.task(task_id)
            if task.status is not TaskStatus.AWAITING_APPROVAL:
                return False
            run = self._latest_run(session, task)
            open_requests = session.approvals(run_id=run.id, status=ApprovalStatus.PENDING)
            for item in open_requests:
                if not approvals.allowed(
                    session, task.project_id, item.command, self.autonomy, run
                ):
                    return False
            for item in open_requests:
                session.save_approval(
                    item.evolve(status=ApprovalStatus.APPROVED, decided_at=utc_now())
                )
            change_task(session, task, state.transition(task, TaskStatus.VERIFYING))
        return True

    def _cancelled(self, task_id: TaskId) -> Task:
        """Cancel the task and any attempt in progress. The caller holds the task lock."""
        with self._database.transaction() as session:
            task = session.task(task_id)
            cancelled = state.transition(task, TaskStatus.CANCELLED, "cancelled by you")
            if task.status is TaskStatus.RUNNING:
                run = self._latest_run(session, task)
                finish_run(
                    session, task, run.evolve(status=RunStatus.CANCELLED, finished_at=utc_now())
                )
            self._close_requests(session, task)
            change_task(session, task, cancelled)
        self._cancel_flag(task_id).unlink(missing_ok=True)
        return cancelled

    # Rollback

    def plan_rollback(self, task_id: TaskId) -> rollback.RollbackPlan:
        """What rolling back a finished task would undo. Changes nothing."""
        task, repo = self._load(task_id)
        with self._database.read() as session:
            siblings = session.tasks(task.objective_id)
            target = rollback.accepted_work(session, task)
            works = [rollback.accepted_work(session, other) for other in siblings]
        if target is None or not task.writes_files:
            raise ConflictError("only accepted work that changed files can be rolled back")
        if problems := rollback.blockers(siblings):
            raise ConflictError("; ".join(problems))
        current = self._worktrees.integration_head(repo, task.objective_id)
        if not self._worktrees.is_ancestor(repo, target.head, current):
            raise ConflictError("that work is no longer on the objective's integration branch")
        built_on = {
            work.task.id
            for work in works
            if work is not None and self._worktrees.is_ancestor(repo, target.head, work.head)
        }
        reached = rollback.dependents(siblings, built_on | {task.id})
        reopen = tuple(t for t in siblings if t.id in reached and t.status is TaskStatus.DONE)
        return rollback.RollbackPlan(
            target=task,
            to_commit=target.base,
            from_commit=current,
            reopen=reopen,
            your_branches=tuple(self._worktrees.your_branches_containing(repo, target.head)),
        )

    def roll_back(self, task_id: TaskId) -> rollback.RollbackPlan:
        """Undo a finished task and everything accepted on top of it."""
        task, repo = self._load(task_id)
        with self._database.read() as session:
            siblings = [t.id for t in session.tasks(task.objective_id)]
        with ExitStack() as held:
            for sibling in sorted(siblings):
                held.enter_context(self._locked(sibling))
            plan = self.plan_rollback(task_id)
            backup = f"refs/foreman/rollback/{task.objective_id}/{utc_now():%Y%m%d%H%M%S%f}"
            self._worktrees.move_integration(
                repo, task.objective_id, plan.to_commit, plan.from_commit, f"{backup}/integration"
            )
            for item in plan.reopen:
                self._worktrees.retire(repo, item, backup)
            self._reopen(plan, backup)
        return plan

    def _reopen(self, plan: rollback.RollbackPlan, backup: str) -> None:
        objective_id = plan.target.objective_id
        undone = {item.id for item in plan.reopen}
        with self._database.transaction() as session:
            objective = session.objective(objective_id)
            siblings = session.tasks(objective_id)
            run_ids = {run.id for item in plan.reopen for run in session.runs(item.id)}
            summary = memory.note_for_finished_objective(objective, siblings).title
            for entry in session.memories(objective.project_id, limit=100_000):
                written_by_undone = entry.source_run_id in run_ids
                if written_by_undone or (
                    entry.kind is MemoryKind.OBJECTIVE and entry.title == self._safe(summary)
                ):
                    session.forget_memory(entry.id)
            reached = rollback.dependents(siblings, undone)
            for item in siblings:
                if item.id in undone:
                    session.save_task(state.reopen(item, self.limits.task_max_attempts))
                elif item.id in reached and item.status is TaskStatus.READY:
                    session.save_task(state.transition(item, TaskStatus.PENDING))
            for item in plan.reopen:
                emit(
                    session,
                    "task.rolled_back",
                    item,
                    from_commit=plan.from_commit,
                    to_commit=plan.to_commit,
                    kept_at=backup,
                )
            settle(session, objective_id)

    def retry(self, task_id: TaskId) -> Task:
        """Give a blocked task another chance."""
        with self._locked(task_id), self._database.transaction() as session:
            task = session.task(task_id)
            self._require(task, TaskStatus.BLOCKED)
            change_task(session, task, state.unblock(task, self.limits.task_max_attempts))
            return session.task(task_id)

    async def recover(self) -> list[Task]:
        """Resolve work interrupted by a crash or shutdown. Returns tasks that changed."""
        with self._database.read() as session:
            candidates = [task.id for task in session.tasks() if task.status in _ACTIVE]
        recovered = []
        for task_id in candidates:
            try:
                with self._locked(task_id):
                    if changed := await self._recover_one(task_id):
                        recovered.append(changed)
            except ForemanError as error:
                # Locked by a live process, or needs the user: leave it and carry on.
                log.info("not recovering %s: %s", task_id, error)
        return recovered

    async def _recover_one(self, task_id: TaskId) -> Task | None:
        with self._database.read() as session:
            task = session.task(task_id)
            run = session.latest_run(task_id)
        if task.status is TaskStatus.RUNNING and run and run.backend_id != MANUAL_BACKEND:
            if self._cancel_flag(task_id).exists():
                return self._cancelled(task_id)
            log.warning("recovering interrupted attempt of %s", task_id)
            return self._abandon(
                task_id, FailureCategory.INTERRUPTED, "Foreman stopped during this attempt"
            )
        if task.status is TaskStatus.AWAITING_APPROVAL:
            return await self._verify(task_id) if self._resume_if_allowed(task_id) else None
        if task.status is TaskStatus.VERIFYING:
            log.warning("resuming interrupted verification of %s", task_id)
            return await self._verify(task_id)
        if task.status is TaskStatus.REVIEWING and not self.blockers(task_id):
            # Accepted, but interrupted before it was marked done.
            self._finish(task_id)
            return self._load(task_id)[0]
        return None
