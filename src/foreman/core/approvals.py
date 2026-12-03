"""Whether a command may run, and asking you when it may not yet.

You are asked about an exact program and arguments. In semi-autonomous mode your answer
holds for the project; in supervised mode it holds for one attempt. Refused programs are
never asked about (see ``security.commands``).
"""

from collections.abc import Sequence

from foreman.domain.base import ProjectId, utc_now
from foreman.domain.run import TaskRun
from foreman.domain.safety import ActionKind, Approval, ApprovalStatus, AutonomyLevel
from foreman.domain.task import Task
from foreman.persistence.session import Session
from foreman.security.commands import Risk, classify


class ApprovalNeededError(Exception):
    """Raised when checks cannot run until you answer."""

    def __init__(self, approvals: Sequence[Approval]) -> None:
        super().__init__("; ".join(approval.summary for approval in approvals))
        self.approvals = tuple(approvals)


def describe(command: Sequence[str]) -> str:
    return " ".join(command)


def _action(command: Sequence[str]) -> ActionKind:
    if classify(command).risk is Risk.INSTALLS:
        return ActionKind.DEPENDENCY_INSTALL
    return ActionKind.COMMAND


def allowed(
    session: Session,
    project_id: ProjectId,
    command: tuple[str, ...],
    autonomy: AutonomyLevel,
    run: TaskRun | None = None,
) -> bool:
    """Has this exact command been approved for this project (or, when supervised, this run)?"""
    granted = session.approvals(
        project_id=project_id, command=command, status=ApprovalStatus.APPROVED
    )
    if autonomy is AutonomyLevel.SUPERVISED:
        return run is not None and any(approval.run_id == run.id for approval in granted)
    return bool(granted)


def request(session: Session, task: Task, run: TaskRun, command: tuple[str, ...]) -> Approval:
    """The open question about ``command`` for this attempt, created if there is none."""
    waiting = session.approvals(run_id=run.id, command=command, status=ApprovalStatus.PENDING)
    if waiting:
        return waiting[0]
    approval = Approval(
        project_id=task.project_id,
        task_id=task.id,
        run_id=run.id,
        action=_action(command),
        summary=f"run {describe(command)} ({classify(command).reason})",
        command=command,
    )
    session.add_approval(approval)
    return approval


def grant(session: Session, project_id: ProjectId, command: tuple[str, ...]) -> Approval | None:
    """Record that you approved ``command`` for the project, unless you already had."""
    if session.approvals(project_id=project_id, command=command, status=ApprovalStatus.APPROVED):
        return None
    approval = Approval(
        project_id=project_id,
        action=_action(command),
        summary=f"run {describe(command)} ({classify(command).reason})",
        command=command,
        status=ApprovalStatus.APPROVED,
        decided_at=utc_now(),
    )
    session.add_approval(approval)
    return approval
