"""The application interface used by the command line now and the desktop app later.

User interfaces talk to :class:`Foreman` only; they hold no orchestration logic.
References such as ``task_3f9a`` may be any unambiguous prefix of an identifier.
"""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from pydantic import ValidationError

from foreman.agents.loader import load_agents
from foreman.config.paths import AppPaths
from foreman.config.settings import Settings, load_settings
from foreman.core.agents import AgentRegistry
from foreman.core.orchestrator import Orchestrator
from foreman.core.plan import PlanSpec, load_plan
from foreman.core.planning import extract_plan_text, parse_draft, planning_spec
from foreman.core.rollback import RollbackPlan
from foreman.core.scheduler import Scheduler
from foreman.core.state import STARTABLE
from foreman.domain.backend import HealthState, HealthStatus
from foreman.domain.base import (
    MANUAL_BACKEND,
    ApprovalId,
    CheckId,
    ObjectiveId,
    ProjectId,
    TaskId,
)
from foreman.domain.errors import ConflictError, ForemanError, NotFoundError, PlanError
from foreman.domain.events import Event
from foreman.domain.evidence import RunEvidence
from foreman.domain.project import Objective, Project
from foreman.domain.run import TaskRun
from foreman.domain.safety import Approval, ApprovalStatus
from foreman.domain.task import ManualCheck, Task, TaskStatus
from foreman.observability.logging import configure_logging
from foreman.persistence.database import Database
from foreman.providers.claude_code import BACKEND_ID as CLAUDE_CODE
from foreman.providers.claude_code.health import check_health
from foreman.security.credentials import SecretStore, Vault
from foreman.security.redaction import Redactor
from foreman.service.agents import AgentService
from foreman.service.dashboard import DashboardService
from foreman.service.delivery import DeliveryService
from foreman.service.doctor import Finding, examine
from foreman.service.engines import EngineContext, EngineFactory, Engines
from foreman.service.memory import MemoryService
from foreman.service.providers import ProviderService
from foreman.service.reports import ObjectiveReport, ReportService
from foreman.service.settings import SettingsService
from foreman.tools.process import ProcessRunner
from foreman.tools.sandbox import check_image
from foreman.workspace.git import Git
from foreman.workspace.worktrees import Worktrees, integration_branch


@dataclass(frozen=True)
class ObjectiveBoard:
    project: Project
    objective: Objective
    tasks: tuple[Task, ...]
    integration_branch: str


@dataclass(frozen=True)
class TaskDetail:
    project: Project
    task: Task
    runs: tuple[TaskRun, ...]
    evidence: RunEvidence | None
    """Evidence for the latest run."""
    blockers: tuple[str, ...]
    """What a task awaiting review still needs."""
    workspace: Path | None
    transcript: Path | None = None
    """The engine's record of the latest attempt."""


@dataclass(frozen=True)
class PlanDraft:
    """A plan a model proposed, checked by Foreman but not yet loaded."""

    task_id: TaskId
    plan: PlanSpec
    text: str
    """The plan as TOML, ready to save and edit."""
    attempts: int


@dataclass(frozen=True)
class LogCheck:
    checked: int
    """Events whose digests match."""
    older: int
    """Events written before digests were kept."""
    broken_at: int | None
    """The first event that was changed or removed, if any."""


@dataclass(frozen=True)
class RunReport:
    attempted: tuple[Task, ...]
    """Each task as it stood after an attempt."""
    paused: dict[str, str]
    refused: dict[TaskId, str]
    waiting: dict[TaskId, str]
    """Startable tasks no engine could take, with the reason."""
    needs_consent: tuple[tuple[Project, tuple[str, ...]], ...]
    """Projects that allow none of the engines their tasks would use."""


@dataclass(frozen=True)
class RouteView:
    task: Task
    chosen: str | None
    reason: str
    order: tuple[tuple[str, str], ...]
    """Each preference with its state, best first."""


@dataclass(frozen=True)
class UsageLine:
    engine: str
    attempts: int
    input_tokens: int
    output_tokens: int
    unreported: int
    """Attempts for which no token count was reported."""
    estimated_cost_usd: Decimal | None


class Foreman:
    def __init__(
        self,
        paths: AppPaths,
        settings: Settings,
        database: Database,
        redactor: Redactor,
        engines: EngineFactory | None = None,
        vault: Vault | None = None,
    ) -> None:
        self.paths = paths
        self.settings = settings
        self._database = database
        self._worktrees = Worktrees(paths.worktrees, Git())
        self._runner = ProcessRunner(redactor)
        loaded = load_agents(paths.agents)
        self._agents = AgentRegistry(loaded.definitions)
        self._orchestrator = Orchestrator(
            database,
            self._worktrees,
            self._runner,
            redactor,
            paths.locks,
            settings.limits,
            self._agents,
            settings.memory,
            settings.autonomy,
            settings.safety.allow_elevated,
        )
        context = EngineContext(paths, settings, self._runner, redactor)
        self._engines = Engines(context, SecretStore(redactor, vault), self._agents, engines)
        self.providers = ProviderService(self._engines)
        self.agents = AgentService(loaded, self._agents, settings, database, paths.agents)
        self.config = SettingsService(paths.config_file, self.apply_settings)
        self.dashboard = DashboardService(database, loaded.problems)
        self.memory = MemoryService(database, redactor, self.project)
        self.delivery = DeliveryService(database, self._worktrees, paths.locks)
        self._reports = ReportService(database, self._orchestrator.blockers)

    @classmethod
    @contextmanager
    def open(
        cls,
        paths: AppPaths,
        engines: EngineFactory | None = None,
        vault: Vault | None = None,
    ) -> Iterator["Foreman"]:
        """Start Foreman's services and close them afterwards. Logs go to file only."""
        paths.ensure()
        settings = load_settings(paths.config_file)
        redactor = Redactor()
        logs = configure_logging(paths, settings.logging.evolve(console=False), redactor)
        try:
            database = Database(paths.database)
            try:
                yield cls(paths, settings, database, redactor, engines, vault)
            finally:
                database.close()
        finally:
            logs.close()

    def apply_settings(self, settings: Settings) -> None:
        """Use new settings from now on. Work already running keeps what it started with."""
        self.settings = settings
        self._orchestrator.configure(
            settings.limits, settings.memory, settings.autonomy, settings.safety.allow_elevated
        )
        self._engines.reconfigure(settings)
        self.agents.use_settings(settings)

    def backends(self) -> list[str]:
        """Every engine that can be allowed for a project or checked."""
        return self._engines.backends

    async def doctor(self) -> list[Finding]:
        """What this computer has and lacks for running Foreman."""
        try:
            ollama: HealthStatus | ForemanError = await self.check_backend("ollama")
        except ForemanError as error:
            ollama = error
        return await examine(
            self.paths,
            self._runner,
            key_probe=lambda: self._engines.secrets.get("foreman-doctor@localhost"),
            ollama=ollama,
            problems=self.dashboard.problems,
        )

    def stop_agent(self, name: str) -> list[Task]:
        """Ask every running task of an agent to stop. They finish their current step."""
        self._agents.get(name)
        with self._database.read() as session:
            running = [
                t for t in session.tasks() if t.agent == name and t.status is TaskStatus.RUNNING
            ]
        return [self._orchestrator.cancel(task.id) for task in running]

    # References

    def _task_id(self, reference: str) -> TaskId:
        with self._database.read() as session:
            return TaskId(session.resolve_id("task", reference))

    # Projects and objectives

    def add_project(self, folder: Path, name: str | None = None) -> Project:
        repo = self._worktrees.inspect_repository(folder.absolute())
        data = self.paths.root.resolve()
        if repo.is_relative_to(data) or data.is_relative_to(repo):
            raise ConflictError("a project cannot contain, or sit inside, Foreman's data folder")
        try:
            project = Project(name=name or repo.name, root_path=str(repo))
        except ValidationError as error:
            raise ConflictError(error.errors()[0]["msg"]) from None
        with self._database.transaction() as session:
            session.add_project(project)
            session.record(
                Event(type="project.added", project_id=project.id, payload={"name": project.name})
            )
        return project

    def projects(self) -> list[Project]:
        with self._database.read() as session:
            return session.projects()

    def project(self, reference: str) -> Project:
        """Find a project by id prefix or exact name."""
        with self._database.read() as session:
            named = [p for p in session.projects() if p.name == reference]
            if len(named) > 1:
                raise ConflictError(f"several projects are named {reference!r}; use an id")
            if named:
                return named[0]
            return session.project(ProjectId(session.resolve_id("project", reference)))

    def set_backend_allowed(self, project_reference: str, backend: str, allowed: bool) -> Project:
        """Give or withdraw consent to send a project's content to a backend."""
        known = self._engines.backends
        if backend not in known:
            raise NotFoundError(f"unknown backend {backend!r}; available: {', '.join(known)}")
        project_id = self.project(project_reference).id
        with self._database.transaction() as session:
            project = session.project(project_id)
            enabled = set(project.enabled_backends)
            enabled = enabled | {backend} if allowed else enabled - {backend}
            project = project.evolve(enabled_backends=tuple(sorted(enabled)))
            session.save_project(project)
            session.record(
                Event(
                    type="project.backends_changed",
                    project_id=project.id,
                    payload={"backend": backend, "allowed": allowed},
                )
            )
        return project

    def read_plan(self, path: Path) -> PlanSpec:
        return load_plan(path)

    def create_objective(
        self, project_reference: str, plan: PlanSpec, *, approve_commands: bool = False
    ) -> ObjectiveBoard:
        """Load a plan. ``approve_commands`` records that you saw its commands and allow them."""
        project = self.project(project_reference)
        objective, tasks = self._orchestrator.add_objective(
            project.id, plan, approve_commands=approve_commands
        )
        return ObjectiveBoard(project, objective, tasks, integration_branch(objective.id))

    # Approvals

    def approvals(
        self, *, pending_only: bool = True, project_reference: str | None = None
    ) -> list[Approval]:
        """Questions waiting for you, or the whole record of answers."""
        project = self.project(project_reference).id if project_reference else None
        with self._database.read() as session:
            return session.approvals(
                status=ApprovalStatus.PENDING if pending_only else None, project_id=project
            )

    def set_sandbox(self, project_reference: str, image: str | None) -> Project:
        """Run the project's checks in a container of ``image``, or here when ``None``.

        Taking the sandbox away, or changing it, withdraws the commands you approved:
        what was safe inside one container may not be safe outside it.
        """
        if image is not None:
            check_image(image)
        found = self.project(project_reference)
        with self._database.transaction() as session:
            project = session.project(found.id)
            changed = project.evolve(sandbox_image=image)
            session.save_project(changed)
            if project.sandbox_image is not None and project.sandbox_image != image:
                granted = session.approvals(project_id=project.id, status=ApprovalStatus.APPROVED)
                for item in granted:
                    session.save_approval(item.evolve(status=ApprovalStatus.REVOKED))
            session.record(
                Event(
                    type="project.sandbox_changed", project_id=project.id, payload={"image": image}
                )
            )
        return changed

    def granted_commands(self, project_reference: str) -> list[Approval]:
        """Commands this project may run without asking."""
        project = self.project(project_reference)
        with self._database.read() as session:
            return session.approvals(status=ApprovalStatus.APPROVED, project_id=project.id)

    def _approval_id(self, reference: str) -> ApprovalId:
        with self._database.read() as session:
            return ApprovalId(session.resolve_id("approval", reference))

    async def decide_approval(self, reference: str, *, approved: bool) -> TaskDetail | None:
        task = await self._orchestrator.decide(self._approval_id(reference), approved=approved)
        return self.task_detail(task.id) if task else None

    def requests_for(self, task_reference: str) -> list[Approval]:
        """The questions a task is waiting for you to answer."""
        task_id = self._task_id(task_reference)
        return [item for item in self.approvals() if item.task_id == task_id]

    async def allow_task(self, task_reference: str) -> TaskDetail:
        """Allow every command the task is waiting for, then let it carry on."""
        waiting = self.requests_for(task_reference)
        if not waiting:
            raise ConflictError("that task is not waiting for any command")
        while waiting:
            await self.decide_approval(waiting[0].id, approved=True)
            waiting = self.requests_for(task_reference)
        return self.task_detail(task_reference)

    async def refuse_task(self, task_reference: str) -> TaskDetail:
        """Refuse what the task is waiting for. It is blocked until you retry it."""
        waiting = self.requests_for(task_reference)
        if not waiting:
            raise ConflictError("that task is not waiting for any command")
        await self.decide_approval(waiting[0].id, approved=False)
        return self.task_detail(task_reference)

    def revoke_approval(self, reference: str) -> None:
        self._orchestrator.revoke(self._approval_id(reference))

    def verify_log(self) -> LogCheck:
        """Has the activity log been altered since it was written?"""
        with self._database.read() as session:
            checked, older, broken = session.verify_chain()
        return LogCheck(checked, older, broken)

    # Rollback

    def plan_rollback(self, task_reference: str) -> RollbackPlan:
        return self._orchestrator.plan_rollback(self._task_id(task_reference))

    def roll_back(self, task_reference: str) -> RollbackPlan:
        return self._orchestrator.roll_back(self._task_id(task_reference))

    # Automatic execution

    async def run(
        self,
        task_reference: str | None = None,
        using: str | None = None,
        objective_reference: str | None = None,
    ) -> RunReport:
        """Have the engines work on every task they may, on one objective, or on one task.

        ``using`` replaces your routing preferences with one ``backend[:model]``.
        """
        only = self._task_id(task_reference) if task_reference else None
        objective = (
            self.boards(objective_reference)[0].objective.id if objective_reference else None
        )
        if only:
            detail = self.task_detail(only)
            if detail.task.status not in STARTABLE:
                raise ConflictError(
                    f"'{detail.task.title}' is {detail.task.status}; it cannot be started now"
                )
        router = self._engines.router(using)
        scheduler = Scheduler(self._orchestrator, router)
        attempted = await scheduler.run_until_idle(only, objective)
        needed: dict[ProjectId, set[str]] = {}
        for task in self._orchestrator.startable():
            if (only and task.id != only) or (objective and task.objective_id != objective):
                continue
            backends = {executor.backend_id for executor in router.plan(task).executors}
            if backends and not any(self._orchestrator.permits(task, b) for b in backends):
                needed.setdefault(task.project_id, set()).update(backends)
        startable = {task.id for task in self._orchestrator.startable()}
        return RunReport(
            tuple(attempted),
            scheduler.paused,
            scheduler.refused,
            {task: why for task, why in scheduler.waiting.items() if task in startable},
            tuple(
                (project, tuple(sorted(needed[project.id])))
                for project in self.projects()
                if project.id in needed
            ),
        )

    async def draft_plan(
        self, project_reference: str, goal: str, using: str | None = None
    ) -> PlanDraft:
        """Have the project-manager agent propose a plan for ``goal``.

        The proposal is checked like any plan and sent back to the agent with the
        reasons if it is not usable. Nothing is loaded: call :meth:`finish_draft`.
        """
        project = self.project(project_reference)
        board = self.create_objective(project.id, planning_spec(goal, self._agents))
        task = board.tasks[0]
        report = await self.run(task.id, using)
        if report.needs_consent:
            wanted = sorted({b for _, backends in report.needs_consent for b in backends})
            self.finish_draft(task.id, keep=False)
            raise ConflictError(
                f"project '{project.name}' has not allowed an engine that could draft a plan. "
                f"Allow one first: {', '.join(wanted)}"
            )
        detail = self.task_detail(task.id)
        if detail.task.status is not TaskStatus.REVIEWING:
            reason = self._why_no_plan(detail)
            self.finish_draft(task.id, keep=False)
            raise PlanError(f"no usable plan was drafted: {reason}")
        reply = detail.runs[-1].summary
        plan, problems = parse_draft(reply, self._agents)
        text = extract_plan_text(reply)
        if plan is None or text is None:
            self.finish_draft(task.id, keep=False)
            raise PlanError("the plan failed its last check: " + "; ".join(problems))
        return PlanDraft(task.id, plan, text, len(detail.runs))

    @staticmethod
    def _why_no_plan(detail: TaskDetail) -> str:
        last = detail.runs[-1] if detail.runs else None
        if last and last.failure:
            return f"{last.failure.category}: {last.failure.message}"
        failed = (
            [c.output_excerpt for c in detail.evidence.checks if not c.passed]
            if detail.evidence
            else []
        )
        if failed:
            return failed[-1].replace("\n", " ")
        return f"the drafting task is {detail.task.status}"

    def finish_draft(self, reference: str, *, keep: bool) -> None:
        """Accept the draft (you read it) or discard it."""
        try:
            if keep:
                self.review_task(reference, approved=True)
            else:
                self.cancel_task(reference)
        except ForemanError:
            if keep:
                raise

    def report(self, objective_reference: str | None = None) -> ObjectiveReport:
        """What happened on an objective (the newest, by default)."""
        return self._reports.objective(
            objective_reference, lambda objective: integration_branch(objective.id)
        )

    def route(self, task_reference: str) -> RouteView:
        """Which engine would attempt a task now, and why the others would not."""
        detail = self.task_detail(task_reference)
        router = self._engines.router()
        scheduler = Scheduler(self._orchestrator, router)
        choice = scheduler.choose(detail.task)
        plan = router.plan(detail.task)
        order = [
            (
                executor.label,
                "allowed"
                if self._orchestrator.permits(detail.task, executor.backend_id)
                else "the project does not allow it",
            )
            for executor in plan.executors
        ]
        return RouteView(
            detail.task,
            choice.executor.label if choice.executor else None,
            choice.reason,
            (*order, *plan.unusable),
        )

    async def check_backend(
        self, name: str = CLAUDE_CODE, *, live: bool = False, model: str | None = None
    ) -> HealthStatus:
        self.paths.ensure()
        if name == CLAUDE_CODE:
            return await check_health(self._runner, self.paths.root, live=live)
        if live and model is None:
            preferred = (
                *self.settings.routing.default,
                *(p for order in self.settings.routing.agents.values() for p in order),
            )
            model = next((p.partition(":")[2] for p in preferred if p.startswith(f"{name}:")), None)
            if model is None:
                raise ConflictError(f"name a model to test: --model MODEL (backend {name})")
        return await self.providers.check(name, model if live else None)

    async def check_all_backends(self) -> list[HealthStatus]:
        """Is each engine ready? Nothing is sent to a model; an engine that cannot be reached
        is reported as such rather than raising."""
        found = []
        for name in self.backends():
            try:
                found.append(await self.check_backend(name))
            except ForemanError as error:
                found.append(
                    HealthStatus(backend_id=name, state=HealthState.UNREACHABLE, detail=str(error))
                )
        return found

    def usage(self) -> list[UsageLine]:
        """Tokens and estimated cost by engine, from the attempts Foreman recorded."""
        with self._database.read() as session:
            runs = session.all_runs()
        grouped: dict[str, list[TaskRun]] = {}
        for run in runs:
            if run.backend_id == MANUAL_BACKEND:
                continue
            engine = f"{run.backend_id}:{run.model}" if run.model else run.backend_id
            grouped.setdefault(engine, []).append(run)
        lines = []
        for engine, group in sorted(grouped.items()):
            costs = [r.usage.estimated_cost_usd for r in group]
            known = [cost for cost in costs if cost is not None]
            lines.append(
                UsageLine(
                    engine,
                    len(group),
                    sum(r.usage.input_tokens or 0 for r in group),
                    sum(r.usage.output_tokens or 0 for r in group),
                    sum(r.usage.input_tokens is None for r in group),
                    sum(known, Decimal(0)) if known else None,
                )
            )
        return lines

    def subscribe(self, listener: Callable[[Event], None]) -> Callable[[], None]:
        """Hear every event this process records. Returns a function to stop."""
        return self._database.subscribe(listener)

    def boards(self, objective_reference: str | None = None) -> list[ObjectiveBoard]:
        with self._database.read() as session:
            if objective_reference is None:
                objectives = session.objectives()
            else:
                found = session.resolve_id("objective", objective_reference)
                objectives = [session.objective(ObjectiveId(found))]
            return [
                ObjectiveBoard(
                    session.project(objective.project_id),
                    objective,
                    tuple(session.tasks(objective.id)),
                    integration_branch(objective.id),
                )
                for objective in objectives
            ]

    # Tasks

    def task_detail(self, reference: str) -> TaskDetail:
        task_id = self._task_id(reference)
        with self._database.read() as session:
            task = session.task(task_id)
            project = session.project(task.project_id)
            runs = tuple(session.runs(task_id))
            evidence = session.evidence(runs[-1].id) if runs else None
        blockers = (
            tuple(self._orchestrator.blockers(task_id))
            if task.status is TaskStatus.REVIEWING
            else ()
        )
        path = self._worktrees.path_for(task)
        transcript = self.paths.runs / runs[-1].id / "transcript.jsonl" if runs else None
        return TaskDetail(
            project,
            task,
            runs,
            evidence,
            blockers,
            path if path.exists() else None,
            transcript if transcript and transcript.is_file() else None,
        )

    def start_task(self, reference: str) -> TaskDetail:
        task_id = self._task_id(reference)
        self._orchestrator.start_manual(task_id)
        return self.task_detail(task_id)

    async def submit_task(self, reference: str) -> TaskDetail:
        task_id = self._task_id(reference)
        await self._orchestrator.submit_manual(task_id)
        return self.task_detail(task_id)

    def review_task(
        self,
        reference: str,
        *,
        approved: bool,
        findings: tuple[str, ...] = (),
        accept_flagged: bool = False,
    ) -> TaskDetail:
        task_id = self._task_id(reference)
        self._orchestrator.review(
            task_id, approved=approved, findings=findings, accept_flagged=accept_flagged
        )
        return self.task_detail(task_id)

    def sign_off(
        self, reference: str, check_reference: str, *, approved: bool, note: str = ""
    ) -> TaskDetail:
        task_id = self._task_id(reference)
        detail = self.task_detail(task_id)
        matches: list[CheckId] = [
            check.id
            for check in detail.task.acceptance_checks
            if isinstance(check, ManualCheck) and check.id.startswith(check_reference)
        ]
        if len(matches) != 1:
            raise NotFoundError(
                f"{check_reference!r} does not identify one manual check of this task"
            )
        self._orchestrator.sign_off(task_id, matches[0], approved=approved, note=note)
        return self.task_detail(task_id)

    def cancel_task(self, reference: str) -> Task:
        return self._orchestrator.cancel(self._task_id(reference))

    def retry_task(self, reference: str) -> Task:
        return self._orchestrator.retry(self._task_id(reference))

    async def recover(self) -> list[Task]:
        return await self._orchestrator.recover()

    # History

    def events(
        self, *, after: int = 0, task_reference: str | None = None, limit: int = 50
    ) -> list[tuple[int, Event]]:
        task_id = self._task_id(task_reference) if task_reference else None
        with self._database.read() as session:
            return session.events(after=after, task_id=task_id, limit=limit)
