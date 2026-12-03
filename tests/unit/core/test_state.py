from typing import Any

import pytest
from pydantic import ValidationError

from foreman.core import state
from foreman.domain.agent import AgentDefinition, ModelPreference
from foreman.domain.base import CheckId, ObjectiveId, ProjectId, RunId, TaskId, utc_now
from foreman.domain.errors import TransitionError
from foreman.domain.evidence import CheckResult, DiffReport, ReviewResult, RunEvidence, SignOff
from foreman.domain.run import RunStatus, TaskRun
from foreman.domain.task import CommandCheck, ManualCheck, Task
from foreman.domain.task import TaskStatus as S

COMMAND = CommandCheck(id=CheckId("check_cmd"), description="tests", argv=("pytest",))
MANUAL = ManualCheck(id=CheckId("check_man"), description="looks right")
RUN = RunId("run_1")


def make_task(status: S = S.REVIEWING, **overrides: Any) -> Task:
    fields: dict[str, Any] = {
        "id": TaskId("task_1"),
        "project_id": ProjectId("proj_1"),
        "objective_id": ObjectiveId("obj_1"),
        "title": "T",
        "description": "D",
        "agent": "coding",
        "writes_files": True,
        "file_scope": ("src",),
        "acceptance_checks": (COMMAND, MANUAL),
        "status": status,
        "attempts": 1,
    }
    return Task(**{**fields, **overrides})


def make_run(**overrides: Any) -> TaskRun:
    fields: dict[str, Any] = {
        "id": RUN,
        "task_id": TaskId("task_1"),
        "attempt": 1,
        "agent": "coding",
        "backend_id": "scripted",
        "selection_reason": "test",
        "status": RunStatus.SUCCEEDED,
        "finished_at": utc_now(),
    }
    fields["started_at"] = fields["finished_at"]
    return TaskRun(**{**fields, **overrides})


def check(exit_code: int | None = 0, expected: int = 0) -> CheckResult:
    return CheckResult(
        run_id=RUN, check_id=COMMAND.id, expected_exit_code=expected, exit_code=exit_code
    )


def diff(**overrides: Any) -> DiffReport:
    fields: dict[str, Any] = {
        "run_id": RUN,
        "base_commit": "a",
        "head_commit": "b",
        "changed_paths": ("src/a.py",),
    }
    return DiffReport(**{**fields, **overrides})


def review(approved: bool = True, who: str = "user", **overrides: Any) -> ReviewResult:
    return ReviewResult(
        run_id=RUN,
        reviewer_agent=who,
        backend_id="manual",
        approved=approved,
        findings=() if approved else ("bad",),
        **overrides,
    )


def sign(approved: bool = True) -> SignOff:
    return SignOff(run_id=RUN, check_id=MANUAL.id, approved=approved)


def evidence(**overrides: Any) -> RunEvidence:
    fields: dict[str, Any] = {
        "run_id": RUN,
        "checks": (check(),),
        "diffs": (diff(),),
        "reviews": (review(),),
        "sign_offs": (sign(),),
    }
    return RunEvidence(**{**fields, **overrides})


def blockers(ev: RunEvidence, task: Task | None = None, run: TaskRun | None = None) -> str:
    return " | ".join(state.completion_blockers(task or make_task(), run or make_run(), ev))


# Transitions


@pytest.mark.parametrize("terminal", [S.DONE, S.FAILED, S.CANCELLED])
def test_terminal_states_never_move(terminal: S) -> None:
    assert not any(state.can_transition(terminal, target) for target in S)


def test_done_and_running_have_their_own_doors() -> None:
    with pytest.raises(TransitionError, match="complete"):
        state.transition(make_task(), S.DONE)
    with pytest.raises(TransitionError, match="start"):
        state.transition(make_task(S.READY), S.RUNNING)


def test_illegal_move_is_refused() -> None:
    with pytest.raises(TransitionError, match="from pending to verifying"):
        state.transition(make_task(S.PENDING), S.VERIFYING)


@pytest.mark.parametrize("status", [S.READY, S.REWORK])
def test_start_counts_the_attempt(status: S) -> None:
    started = state.start(make_task(status, status_detail="old reason"))
    assert (started.status, started.attempts, started.status_detail) == (S.RUNNING, 2, "")


def test_start_needs_an_attempt_and_a_startable_state() -> None:
    with pytest.raises(TransitionError, match="no attempts"):
        state.start(make_task(S.REWORK, attempts=3))
    with pytest.raises(TransitionError):
        state.start(make_task(S.PENDING))


def test_failed_attempts_rework_then_block() -> None:
    assert state.fail_attempt(make_task(S.VERIFYING), "boom").status is S.REWORK
    last = state.fail_attempt(make_task(S.VERIFYING, attempts=3), "boom")
    assert last.status is S.BLOCKED
    assert "boom" in last.status_detail


def test_unblock_extends_only_exhausted_tasks() -> None:
    assert state.unblock(make_task(S.BLOCKED, attempts=3), 2).max_attempts == 5
    fresh = state.unblock(make_task(S.BLOCKED, attempts=0), 2)
    assert (fresh.status, fresh.max_attempts) == (S.PENDING, 3)


# Completion


def test_complete_evidence_finishes_the_task() -> None:
    assert state.complete(make_task(), make_run(), evidence()).status is S.DONE


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"checks": ()}, "check has not run"),
        ({"checks": (check(1),)}, "check failed"),
        ({"checks": (check(None),)}, "check failed"),
        ({"checks": (check(3, expected=3),)}, "check failed"),
        ({"checks": (check(), check(1))}, "check failed"),
        ({"sign_offs": ()}, "awaiting your sign-off"),
        ({"sign_offs": (sign(), sign(False))}, "you rejected"),
        ({"reviews": ()}, "awaiting review"),
        ({"reviews": (review(), review(False))}, "rejected the changes"),
        ({"reviews": (review(who="coding"),)}, "its own work"),
        ({"diffs": ()}, "not been inspected"),
        ({"diffs": (diff(out_of_scope_paths=("src/a.py",)),)}, "outside the task's scope"),
        ({"diffs": (diff(weakened_test_paths=("src/a.py",)),)}, "deleted tests"),
        ({"diffs": (diff(changed_paths=()),)}, "changed none"),
    ],
)
def test_each_gap_blocks_completion(changes: dict[str, Any], expected: str) -> None:
    assert expected in blockers(evidence(**changes))
    with pytest.raises(TransitionError, match="not complete"):
        state.complete(make_task(), make_run(), evidence(**changes))


def test_later_success_replaces_earlier_failure() -> None:
    assert blockers(evidence(checks=(check(1), check(0)))) == ""


def test_a_different_agent_may_review() -> None:
    assert blockers(evidence(reviews=(review(who="reviewer"),))) == ""


def test_only_the_user_can_accept_flagged_changes() -> None:
    flagged = diff(out_of_scope_paths=("src/a.py",))
    accepted = review(accepts_flagged_changes=True)
    assert blockers(evidence(diffs=(flagged,), reviews=(accepted,))) == ""
    with pytest.raises(ValidationError, match="only the user"):
        review(who="reviewer", accepts_flagged_changes=True)
    with pytest.raises(ValidationError, match="cannot accept"):
        review(False, accepts_flagged_changes=True)


def test_read_only_task_may_change_nothing() -> None:
    task = make_task(writes_files=False, file_scope=())
    assert blockers(evidence(diffs=(diff(changed_paths=()),)), task=task) == ""


def test_evidence_must_belong_to_a_successful_run_under_review() -> None:
    assert "not awaiting review" in blockers(evidence(), task=make_task(S.VERIFYING))
    assert "does not belong" in blockers(evidence(), run=make_run(task_id=TaskId("task_2")))
    cancelled = make_run(status=RunStatus.CANCELLED)
    assert "did not finish" in blockers(evidence(), run=cancelled)
    with pytest.raises(ValidationError, match="another run"):
        RunEvidence(run_id=RunId("run_2"), checks=(check(),))


def test_no_agent_can_impersonate_the_user() -> None:
    with pytest.raises(ValidationError, match="reserved"):
        AgentDefinition(
            name="user",
            display_name="x",
            instructions="x",
            model_preferences=(ModelPreference(backend_id="ollama"),),
        )
