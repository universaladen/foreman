"""Gather Foreman's own evidence about a finished attempt.

Nothing here trusts what an agent reported: changes are read from git and checks
are run by Foreman.
"""

import asyncio
import re
from collections.abc import Sequence
from pathlib import Path
from uuid import uuid4

from foreman.core import approvals
from foreman.core.agents import AgentRegistry
from foreman.core.ledger import emit
from foreman.core.planning import plan_problems
from foreman.domain.errors import WorkspaceError
from foreman.domain.evidence import CheckResult, DiffReport
from foreman.domain.run import TaskRun
from foreman.domain.safety import AutonomyLevel
from foreman.domain.scope import path_in_scope
from foreman.domain.task import CommandCheck, SummaryCheck, Task
from foreman.persistence.database import Database
from foreman.security.commands import classify
from foreman.security.redaction import Redactor
from foreman.tools.process import ProcessResult, ProcessRunner
from foreman.tools.sandbox import docker_command, stop_command
from foreman.workspace.worktrees import Change, Worktrees

_OUTPUT_EXCERPT = 4000
_STOP_SECONDS = 60
_DOCKER_FAILED = 125
"""``docker run`` exits with this when the container itself could not be started."""

_DOCKER_UNREACHABLE = (
    "cannot connect to the docker daemon",
    "failed to connect to the docker",
    "error during connect",
)


def _sandbox_failed(outcome: ProcessResult) -> bool:
    """Did Docker itself fail, as opposed to the check inside it?"""
    if outcome.exit_code is None:
        return True
    said = outcome.output.lower()
    if outcome.exit_code == _DOCKER_FAILED and "docker:" in said:
        return True
    return outcome.exit_code != 0 and any(phrase in said for phrase in _DOCKER_UNREACHABLE)


_TEST_PATH = re.compile(
    r"(^|/)(tests?|__tests__|spec)/"
    r"|(^|/)test_[^/]*$"
    r"|_test\.[^/]+$"
    r"|\.(test|spec)\.[^/]+$",
    re.IGNORECASE,
)


def inspect_changes(
    task: Task,
    run: TaskRun,
    base: str,
    head: str,
    changes: list[Change],
    agent_scope: Sequence[str] = (),
    secrets: Sequence[str] = (),
) -> DiffReport:
    """Compare what changed with what the task, and its agent, allow."""
    outside = [
        change.path
        for change in changes
        if change.is_link
        or not task.writes_files
        or not path_in_scope(change.path, task.file_scope)
        or (agent_scope and not path_in_scope(change.path, agent_scope))
    ]
    deleted_tests = [c.path for c in changes if c.status == "D" and _TEST_PATH.search(c.path)]
    return DiffReport(
        run_id=run.id,
        base_commit=base,
        head_commit=head,
        changed_paths=tuple(change.path for change in changes),
        out_of_scope_paths=tuple(outside),
        weakened_test_paths=tuple(deleted_tests),
        secret_paths=tuple(path for path in secrets if path in {c.path for c in changes}),
    )


class Verifier:
    def __init__(
        self,
        database: Database,
        worktrees: Worktrees,
        runner: ProcessRunner,
        agents: AgentRegistry | None = None,
        redactor: Redactor | None = None,
    ) -> None:
        self._database = database
        self._worktrees = worktrees
        self._runner = runner
        self._agents = agents or AgentRegistry(())
        self._redactor = redactor or Redactor()

    async def gather(
        self,
        repo: Path,
        task: Task,
        run: TaskRun,
        agent_scope: Sequence[str] = (),
        autonomy: AutonomyLevel = AutonomyLevel.SEMI_AUTONOMOUS,
    ) -> None:
        """Record the diff report and check results for ``run``.

        Safe to repeat after an interruption: the commit recorded the first time
        is the one that gets checked again.
        """
        with self._database.read() as session:
            report = session.evidence(run.id).diff
        if report is None:
            workspace = self._worktrees.open(repo, task)
            head = self._worktrees.checkpoint(
                workspace, f"Foreman: {task.title} (attempt {run.attempt})"
            )
            base, changes = self._worktrees.changes(repo, task, head)
            added = self._worktrees.added_lines(repo, base, head)
            secrets = [path for path, text in added.items() if self._redactor.holds_secret(text)]
            report = inspect_changes(task, run, base, head, changes, agent_scope, secrets)
            with self._database.transaction() as session:
                session.add_evidence(report)
                emit(
                    session,
                    "diff.recorded",
                    task,
                    run,
                    head=head,
                    changed=len(report.changed_paths),
                    out_of_scope=list(report.out_of_scope_paths),
                    deleted_tests=list(report.weakened_test_paths),
                    secrets=list(report.secret_paths),
                )

        for summary_check in (c for c in task.acceptance_checks if isinstance(c, SummaryCheck)):
            self._record(task, run, self._read_summary(run, summary_check, repo))

        commands = self._permitted(task, run, autonomy)
        if not commands:
            return
        with self._database.read() as session:
            image = session.project(task.project_id).sandbox_image
        with self._worktrees.verification_copy(repo, task, report.head_commit) as folder:
            for check in commands:
                outcome = await self._run_check(check, folder, image, run)
                self._record(
                    task,
                    run,
                    CheckResult(
                        run_id=run.id,
                        check_id=check.id,
                        expected_exit_code=check.expected_exit_code,
                        exit_code=outcome.exit_code,
                        output_excerpt=outcome.output[-_OUTPUT_EXCERPT:],
                    ),
                )

    async def _run_check(
        self, check: CommandCheck, folder: Path, image: str | None, run: TaskRun
    ) -> ProcessResult:
        """Run one check here, or inside the project's sandbox."""
        if image is None:
            return await self._runner.run(
                check.argv, cwd=folder, timeout_seconds=check.timeout_seconds
            )
        name = f"foreman-{run.id[-12:]}-{uuid4().hex[:8]}"
        command = docker_command(image, folder, check.argv, name=name)
        try:
            outcome = await self._runner.run(
                command, cwd=folder, timeout_seconds=check.timeout_seconds
            )
        except asyncio.CancelledError:
            # Ending the docker client leaves the container running.
            await self._stop_container(name, folder)
            raise
        if outcome.timed_out:
            await self._stop_container(name, folder)
        elif _sandbox_failed(outcome):
            # Not the agent's fault, so it must not cost an attempt.
            raise WorkspaceError(f"the Docker sandbox could not run: {outcome.output[-600:]}")
        return outcome

    async def _stop_container(self, name: str, folder: Path) -> None:
        await self._runner.run(stop_command(name), cwd=folder, timeout_seconds=_STOP_SECONDS)

    def _permitted(self, task: Task, run: TaskRun, autonomy: AutonomyLevel) -> list[CommandCheck]:
        """The command checks that may run now.

        Refused programs are recorded as failed and never run. If any other command has
        not been approved, nothing runs: you are asked first.
        """
        runnable = []
        for check in task.acceptance_checks:
            if not isinstance(check, CommandCheck):
                continue
            verdict = classify(check.argv)
            if verdict.forbidden:
                self._record(
                    task,
                    run,
                    CheckResult(
                        run_id=run.id,
                        check_id=check.id,
                        expected_exit_code=check.expected_exit_code,
                        exit_code=None,
                        output_excerpt=f"refused by policy: {verdict.reason}",
                    ),
                )
            else:
                runnable.append(check)
        with self._database.transaction() as session:
            waiting = [
                approvals.request(session, task, run, check.argv)
                for check in runnable
                if not approvals.allowed(session, task.project_id, check.argv, autonomy, run)
            ]
            for item in waiting:
                emit(
                    session, "approval.requested", task, run, approval=item.id, summary=item.summary
                )
        if waiting:
            raise approvals.ApprovalNeededError(waiting)
        return runnable

    def _read_summary(self, run: TaskRun, check: SummaryCheck, repo: Path) -> CheckResult:
        """Look for each phrase in what the agent said, ignoring case, and judge any plan."""
        said = run.summary.lower()
        problems = []
        if missing := [phrase for phrase in check.mentions if phrase.lower() not in said]:
            problems.append(f"the summary does not mention: {', '.join(missing)}")
        if check.plan:
            problems += plan_problems(run.summary, self._agents, repo)
        return CheckResult(
            run_id=run.id,
            check_id=check.id,
            expected_exit_code=0,
            exit_code=1 if problems else 0,
            output_excerpt="\n".join(problems),
        )

    def _record(self, task: Task, run: TaskRun, result: CheckResult) -> None:
        with self._database.transaction() as session:
            session.add_evidence(result)
            emit(
                session,
                "check.recorded",
                task,
                run,
                check_id=result.check_id,
                passed=result.passed,
                exit_code=result.exit_code,
            )
