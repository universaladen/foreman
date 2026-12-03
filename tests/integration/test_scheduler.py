"""Automatic execution, using a scripted stand-in for the engines of later phases."""

import asyncio
from pathlib import Path

import pytest

from conftest import PYTHON
from foreman.core.executor import Assignment
from foreman.core.scheduler import Scheduler
from foreman.domain.errors import (
    AuthenticationError,
    BackendError,
    BackendUnavailableError,
    ConflictError,
    FailureCategory,
    RateLimitError,
    RefusalError,
)
from foreman.domain.run import RunStatus, Usage
from foreman.domain.task import Task
from foreman.domain.task import TaskStatus as S
from foreman.security.redaction import REDACTED
from foreman.service.app import Foreman
from support import (
    ScriptedExecutor,
    load,
    read_only_spec,
    set_value,
    task_spec,
    tasks_by_title,
)

OK = {"description": "always", "run": [PYTHON, "-c", "pass"]}


def run_all(app: Foreman, executor: ScriptedExecutor) -> list[Task]:
    scheduler = Scheduler(app._orchestrator, [executor])
    return asyncio.run(scheduler.run_until_idle())


def test_runs_a_task_and_verifies_it(app: Foreman, repo: Path) -> None:
    (task,) = load(app, repo, task_spec()).tasks
    (result,) = run_all(app, ScriptedExecutor())
    assert result.status is S.REVIEWING
    (record,) = app.task_detail(task.id).runs
    assert (record.status, record.backend_id, record.session_id) == (
        RunStatus.SUCCEEDED,
        "scripted",
        "session-1",
    )
    assert "coding" in record.selection_reason


def test_wrong_work_is_retried_until_blocked(app: Foreman, repo: Path) -> None:
    (task,) = load(app, repo, task_spec()).tasks
    executor = ScriptedExecutor(lambda a: set_value(a.workspace, 100 + a.run.attempt))
    results = run_all(app, executor)
    assert [r.status for r in results] == [S.REWORK, S.REWORK, S.BLOCKED]
    assert app.task_detail(task.id).task.attempts == 3


def test_a_second_attempt_can_succeed(app: Foreman, repo: Path) -> None:
    load(app, repo, task_spec())
    executor = ScriptedExecutor(lambda a: set_value(a.workspace, a.run.attempt))
    assert [r.status for r in run_all(app, executor)] == [S.REWORK, S.REVIEWING]


def test_concurrency_is_limited_and_writers_do_not_overlap(app: Foreman, repo: Path) -> None:
    readers = [read_only_spec(key) for key in "abcd"]
    load(app, repo, *readers, task_spec("w1", check=[OK]), task_spec("w2", check=[OK]))
    executor = ScriptedExecutor(lambda a: None, delay=0.3)
    run_all(app, executor)
    assert executor.most_running == app.settings.limits.max_parallel_runs == 2
    statuses = {title: task.status for title, task in tasks_by_title(app).items()}
    # The second writer waits until the first is accepted.
    assert statuses.pop("Task w2") is S.READY
    assert set(statuses.values()) == {S.REVIEWING}


def test_tasks_without_a_suitable_executor_are_left(app: Foreman, repo: Path) -> None:
    (task,) = load(app, repo, read_only_spec(agent="research")).tasks
    assert run_all(app, ScriptedExecutor()) == []
    assert app.task_detail(task.id).task.status is S.READY


def fail_with(error: Exception) -> ScriptedExecutor:
    def action(assignment: Assignment) -> None:
        raise error

    return ScriptedExecutor(action)


@pytest.mark.parametrize(
    ("error", "category"),
    [
        (RuntimeError("bug"), FailureCategory.INTERNAL),
        (TimeoutError(), FailureCategory.TIMEOUT),
        (RefusalError("no", backend_id="scripted"), FailureCategory.REFUSED),
    ],
)
def test_executor_failures_are_recorded_and_bounded(
    app: Foreman, repo: Path, error: Exception, category: FailureCategory
) -> None:
    (task,) = load(app, repo, task_spec()).tasks
    run_all(app, fail_with(error))
    detail = app.task_detail(task.id)
    assert detail.task.status is S.BLOCKED
    assert len(detail.runs) == 3
    assert all(r.failure and r.failure.category is category for r in detail.runs)


@pytest.mark.parametrize(
    "error",
    [
        RateLimitError("limit reached", backend_id="scripted"),
        BackendUnavailableError("down", backend_id="scripted"),
    ],
)
def test_outages_pause_the_engine_without_using_up_attempts(
    app: Foreman, repo: Path, error: BackendError
) -> None:
    load(app, repo, read_only_spec("a"), read_only_spec("b"))
    executor = fail_with(error)
    executor.max_sessions = 1
    scheduler = Scheduler(app._orchestrator, [executor])
    for round_number in range(1, 6):
        asyncio.run(Scheduler(app._orchestrator, [executor]).run_until_idle())
        assert len(executor.seen) == round_number
    asyncio.run(scheduler.run_until_idle())
    assert "scripted" in scheduler.paused
    tasks = tasks_by_title(app).values()
    assert all(task.status in (S.READY, S.REWORK) for task in tasks)
    assert all(task.max_attempts - task.attempts == 3 for task in tasks)


def test_a_project_must_allow_the_engine(app: Foreman, repo: Path) -> None:
    (task,) = load(app, repo, task_spec()).tasks
    executor = ScriptedExecutor()
    executor.backend_id = "other-engine"
    assert asyncio.run(Scheduler(app._orchestrator, [executor]).run_until_idle()) == []
    with pytest.raises(ConflictError, match="does not allow"):
        asyncio.run(app._orchestrator.run_attempt(task.id, executor))
    assert executor.seen == []
    assert app.task_detail(task.id).runs == ()


def test_session_limit_holds_across_processes(app: Foreman, repo: Path) -> None:
    first, second = load(app, repo, read_only_spec("a"), read_only_spec("b")).tasks
    executor = ScriptedExecutor(lambda a: None, delay=60, max_sessions=1)

    async def main() -> None:
        job = asyncio.create_task(app._orchestrator.run_attempt(first.id, executor))
        while not executor.seen:
            await asyncio.sleep(0.05)
        # A second caller, as another process would be, finds no free session.
        with pytest.raises(ConflictError, match="in use"):
            await app._orchestrator.run_attempt(second.id, executor)
        job.cancel()
        with pytest.raises(asyncio.CancelledError):
            await job

    asyncio.run(main())
    assert app.task_detail(second.id).runs == ()


def test_the_scheduler_respects_the_engine_session_limit(app: Foreman, repo: Path) -> None:
    load(app, repo, read_only_spec("a"), read_only_spec("b"), read_only_spec("c"))
    executor = ScriptedExecutor(lambda a: None, delay=0.2, max_sessions=1)
    run_all(app, executor)
    assert (executor.most_running, len(executor.seen)) == (1, 3)


def test_one_task_can_be_run_alone(app: Foreman, repo: Path) -> None:
    _, second = load(app, repo, read_only_spec("a"), read_only_spec("b")).tasks
    executor = ScriptedExecutor(lambda a: None)
    asyncio.run(Scheduler(app._orchestrator, [executor]).run_until_idle(second.id))
    assert executor.seen == [second.title]


def test_a_retry_is_told_why_and_given_the_session(app: Foreman, repo: Path) -> None:
    load(app, repo, task_spec())
    executor = ScriptedExecutor(lambda a: set_value(a.workspace, a.run.attempt))
    run_all(app, executor)
    first, second = executor.assignments
    assert (first.feedback, first.previous_session) == ((), None)
    assert first.objective == "Improve the app"
    assert second.previous_session == "session-1"
    assert "Check 'value is 2' failed with exit code 1" in second.feedback[0]


def test_a_session_the_model_never_answered_is_not_resumed(app: Foreman, repo: Path) -> None:
    (task,) = load(app, repo, task_spec()).tasks

    def refuse(assignment: Assignment) -> None:
        assignment.report.session("empty-session", None)
        assignment.report.usage(Usage(input_tokens=0, output_tokens=0))
        raise AuthenticationError("refused", backend_id="scripted")

    run_all(app, ScriptedExecutor(refuse))
    app.retry_task(task.id)
    executor = ScriptedExecutor()
    run_all(app, executor)
    (assignment,) = executor.assignments
    assert assignment.previous_session is None
    assert "refused" in assignment.feedback[0]


def test_review_findings_reach_the_next_attempt(app: Foreman, repo: Path) -> None:
    (task,) = load(app, repo, read_only_spec()).tasks
    executor = ScriptedExecutor(lambda a: set_value(a.workspace, 9))
    run_all(app, executor)
    check = app.task_detail(task.id).task.acceptance_checks[0].id
    app.sign_off(task.id, check, approved=False, note="wrong tone")
    run_all(app, executor)
    notes = "\n".join(executor.assignments[1].feedback)
    assert "The user rejected 'you agree'. wrong tone" in notes
    assert "outside the scope" in notes


@pytest.mark.parametrize("outlives_engine", [False, True])
def test_a_running_attempt_can_be_cancelled_from_outside(
    app: Foreman, repo: Path, outlives_engine: bool
) -> None:
    (task,) = load(app, repo, task_spec()).tasks
    executor = ScriptedExecutor(delay=60)

    async def main() -> None:
        job = asyncio.create_task(Scheduler(app._orchestrator, [executor]).run_until_idle())
        while not executor.seen:
            await asyncio.sleep(0.05)
        assert app.cancel_task(task.id).status is S.RUNNING
        if outlives_engine:
            job.cancel()
            with pytest.raises(asyncio.CancelledError):
                await job
        else:
            (result,) = await asyncio.wait_for(job, 10)
            assert result.status is S.CANCELLED
        assert executor.running == 0

    asyncio.run(main())
    if not outlives_engine:
        detail = app.task_detail(task.id)
        assert detail.runs[0].status is RunStatus.CANCELLED
        assert any(e.type == "task.cancel_requested" for _, e in app.events(limit=50))


def test_recovery_honours_a_pending_cancellation(app: Foreman, repo: Path) -> None:
    (task,) = load(app, repo, task_spec()).tasks
    app._orchestrator._begin(task.id, agent="coding", backend_id="scripted", reason="test")
    (app.paths.locks / f"{task.id}.cancel").touch()
    (recovered,) = asyncio.run(app.recover())
    assert recovered.status is S.CANCELLED


def test_sign_in_problems_block_at_once_and_are_redacted(app: Foreman, repo: Path) -> None:
    secret = "sk-" + "Ww3" * 14
    (task,) = load(app, repo, task_spec()).tasks
    run_all(app, fail_with(AuthenticationError(f"bad key {secret}", backend_id="scripted")))
    detail = app.task_detail(task.id)
    assert detail.task.status is S.BLOCKED
    assert len(detail.runs) == 1
    assert secret not in str(detail)
    assert REDACTED in detail.task.status_detail
    assert secret not in str(app.events(limit=100))


def test_stopping_the_scheduler_records_an_interruption(app: Foreman, repo: Path) -> None:
    (task,) = load(app, repo, task_spec()).tasks
    executor = ScriptedExecutor(delay=60)

    async def main() -> None:
        job = asyncio.create_task(Scheduler(app._orchestrator, [executor]).run_until_idle())
        while not executor.seen:
            await asyncio.sleep(0.05)
        job.cancel()
        with pytest.raises(asyncio.CancelledError):
            await job

    asyncio.run(main())
    detail = app.task_detail(task.id)
    assert detail.task.status is S.REWORK
    assert detail.runs[0].failure is not None
    assert detail.runs[0].failure.category is FailureCategory.INTERRUPTED


def test_a_task_that_cannot_start_does_not_stall_the_rest(app: Foreman, repo: Path) -> None:
    load(app, repo, read_only_spec("stuck"), read_only_spec("fine"))
    stuck = tasks_by_title(app)["Task stuck"]
    occupied = app.paths.worktrees / stuck.id
    occupied.mkdir()
    run_all(app, ScriptedExecutor(lambda a: None))
    statuses = {title: task.status for title, task in tasks_by_title(app).items()}
    assert statuses == {"Task stuck": S.BLOCKED, "Task fine": S.REVIEWING}


def test_a_task_in_use_cannot_be_changed_or_recovered(app: Foreman, repo: Path) -> None:
    (task,) = load(app, repo, task_spec()).tasks
    executor = ScriptedExecutor(delay=60)

    async def main() -> None:
        job = asyncio.create_task(app._orchestrator.run_attempt(task.id, executor))
        while not executor.seen:
            await asyncio.sleep(0.05)
        # The task is locked while an engine works on it.
        with pytest.raises(ConflictError, match="right now"):
            app.retry_task(task.id)
        assert await app.recover() == []
        job.cancel()
        with pytest.raises(asyncio.CancelledError):
            await job

    asyncio.run(main())


def test_manual_submission_is_refused_for_engine_work(app: Foreman, repo: Path) -> None:
    (task,) = load(app, repo, task_spec()).tasks
    # An engine attempt whose process is gone: running, not locked, not manual.
    app._orchestrator._begin(task.id, agent="coding", backend_id="scripted", reason="test")
    with pytest.raises(ConflictError, match="being run by scripted"):
        asyncio.run(app.submit_task(task.id))


def test_recovery_leaves_hand_work_alone(app: Foreman, repo: Path) -> None:
    (task,) = load(app, repo, task_spec()).tasks
    app.start_task(task.id)
    assert asyncio.run(app.recover()) == []
    assert app.task_detail(task.id).task.status is S.RUNNING
