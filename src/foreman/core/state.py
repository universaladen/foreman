"""The task state machine and the rule for when a task is done. Pure functions.

``AWAITING_APPROVAL`` holds a task whose checks may not run until you allow them.
``FAILED`` has no transitions: exhausted tasks become ``BLOCKED`` so you can decide
what happens next. ``DONE`` is left only by :func:`reopen`, which rollback uses.
"""

from foreman.domain.base import USER_ACTOR
from foreman.domain.errors import TransitionError
from foreman.domain.evidence import RunEvidence
from foreman.domain.run import RunStatus, TaskRun
from foreman.domain.task import ManualCheck, Task
from foreman.domain.task import TaskStatus as S

_ALLOWED: dict[S, frozenset[S]] = {
    S.PENDING: frozenset({S.READY, S.BLOCKED, S.CANCELLED}),
    S.READY: frozenset({S.RUNNING, S.PENDING, S.BLOCKED, S.CANCELLED}),
    S.RUNNING: frozenset({S.VERIFYING, S.REWORK, S.BLOCKED, S.CANCELLED}),
    S.VERIFYING: frozenset({S.REVIEWING, S.REWORK, S.BLOCKED, S.CANCELLED, S.AWAITING_APPROVAL}),
    S.AWAITING_APPROVAL: frozenset({S.VERIFYING, S.BLOCKED, S.CANCELLED}),
    S.REVIEWING: frozenset({S.DONE, S.REWORK, S.BLOCKED, S.CANCELLED}),
    S.REWORK: frozenset({S.RUNNING, S.BLOCKED, S.CANCELLED}),
    S.BLOCKED: frozenset({S.PENDING, S.CANCELLED}),
}

STARTABLE = frozenset({S.READY, S.REWORK})
OCCUPIES_WRITER_SLOT = frozenset(
    {S.RUNNING, S.VERIFYING, S.AWAITING_APPROVAL, S.REVIEWING, S.REWORK}
)
"""A writing task in one of these states has unaccepted changes in flight."""


def can_transition(current: S, target: S) -> bool:
    return target in _ALLOWED.get(current, frozenset())


def _move(task: Task, target: S, detail: str) -> Task:
    if not can_transition(task.status, target):
        raise TransitionError(f"task cannot go from {task.status} to {target}")
    return task.evolve(status=target, status_detail=detail)


def transition(task: Task, target: S, detail: str = "") -> Task:
    """Move a task to any state except the two with their own rules."""
    if target is S.DONE:
        raise TransitionError("only complete() can mark a task done")
    if target is S.RUNNING:
        raise TransitionError("only start() can begin an attempt")
    return _move(task, target, detail)


def start(task: Task) -> Task:
    """Begin an attempt."""
    if task.status in STARTABLE and task.attempts >= task.max_attempts:
        raise TransitionError("no attempts left")
    moved = _move(task, S.RUNNING, "")
    return moved.evolve(attempts=task.attempts + 1)


def fail_attempt(task: Task, detail: str) -> Task:
    """Send the task back for rework, or block it if no attempts remain."""
    if task.attempts < task.max_attempts:
        return transition(task, S.REWORK, detail)
    return transition(task, S.BLOCKED, f"no attempts left. Last problem: {detail}")


def refund_attempt(task: Task) -> Task:
    """Do not hold an outage or a usage limit against the task.

    Attempt numbers stay unique, so the allowance grows instead.
    """
    return task.evolve(max_attempts=task.max_attempts + 1)


def unblock(task: Task, extra_attempts: int) -> Task:
    """The user's decision to try a blocked task again. History is kept."""
    moved = transition(task, S.PENDING)
    if task.attempts < task.max_attempts:
        return moved
    return moved.evolve(max_attempts=task.attempts + extra_attempts)


def reopen(task: Task, extra_attempts: int) -> Task:
    """Undo ``DONE`` after the work has been rolled back. Only rollback calls this."""
    if task.status is not S.DONE:
        raise TransitionError(f"only finished tasks can be reopened; this one is {task.status}")
    allowance = max(task.max_attempts, task.attempts + extra_attempts)
    return task.evolve(status=S.PENDING, status_detail="rolled back", max_attempts=allowance)


def completion_blockers(task: Task, run: TaskRun, evidence: RunEvidence) -> list[str]:
    """Everything still preventing ``task`` from being done. Empty means it may be."""
    if task.status is not S.REVIEWING:
        return [f"task is {task.status}, not awaiting review"]
    if run.task_id != task.id or evidence.run_id != run.id:
        return ["the evidence does not belong to this task"]
    if run.status is not RunStatus.SUCCEEDED:
        return ["the run did not finish successfully"]

    blockers: list[str] = []
    for check in task.acceptance_checks:
        if isinstance(check, ManualCheck):
            sign_off = evidence.sign_off(check.id)
            if sign_off is None:
                blockers.append(f"awaiting your sign-off: {check.description} ({check.id})")
            elif not sign_off.approved:
                blockers.append(f"you rejected: {check.description}")
        else:
            result = evidence.check_result(check.id)
            if result is None:
                blockers.append(f"check has not run: {check.description}")
            elif result.expected_exit_code != check.expected_exit_code or not result.passed:
                blockers.append(f"check failed: {check.description}")

    review = evidence.reviews[-1] if evidence.reviews else None
    if review is None:
        blockers.append("awaiting review")
    elif not review.approved:
        blockers.append("the review rejected the changes")
    elif review.reviewer_agent != USER_ACTOR and review.reviewer_agent == run.agent:
        blockers.append("an agent cannot approve its own work")

    diff = evidence.diff
    if diff is None:
        blockers.append("changes have not been inspected")
        return blockers
    flags = []
    if diff.out_of_scope_paths:
        flags.append(f"changes outside the task's scope: {', '.join(diff.out_of_scope_paths)}")
    if diff.weakened_test_paths:
        flags.append(f"deleted tests: {', '.join(diff.weakened_test_paths)}")
    if diff.secret_paths:
        flags.append(f"what looks like a password or key was added: {', '.join(diff.secret_paths)}")
    if task.writes_files and not diff.changed_paths:
        flags.append("the task was meant to change files and changed none")
    accepted = any(r.accepts_flagged_changes for r in evidence.reviews)
    if not accepted:
        blockers.extend(flags)
    return blockers


def complete(task: Task, run: TaskRun, evidence: RunEvidence) -> Task:
    """Mark a task done. The only way to reach ``DONE``."""
    if blockers := completion_blockers(task, run, evidence):
        raise TransitionError("task is not complete: " + "; ".join(blockers))
    return _move(task, S.DONE, "")
