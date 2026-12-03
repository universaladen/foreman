from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from pydantic import ValidationError

from foreman.domain.agent import AgentDefinition, ModelPreference
from foreman.domain.base import CheckId, ProjectId, RunId, TaskId, utc_now
from foreman.domain.errors import (
    AuthenticationError,
    BackendError,
    BackendTimeoutError,
    BackendUnavailableError,
    ContextTooLargeError,
    FailureCategory,
    RateLimitError,
    RefusalError,
)
from foreman.domain.events import Event
from foreman.domain.evidence import CheckResult, DiffReport, ReviewResult
from foreman.domain.memory import MemoryEntry, MemoryKind, MemoryOrigin, TrustLevel
from foreman.domain.project import Project
from foreman.domain.run import FailureInfo, RunStatus, TaskRun, Usage
from foreman.domain.safety import ActionKind, Approval, ApprovalStatus, AutonomyLevel


def make_run(**overrides: Any) -> TaskRun:
    fields: dict[str, Any] = {
        "task_id": TaskId("task_1"),
        "attempt": 1,
        "agent": "coding",
        "backend_id": "claude-code",
        "selection_reason": "first preference",
    }
    return TaskRun(**{**fields, **overrides})


# Projects


def test_project_defaults_are_conservative() -> None:
    project = Project(name="Shop", root_path="C:/Users/me/shop")
    assert project.root_path == "C:\\Users\\me\\shop"
    assert project.autonomy is AutonomyLevel.SEMI_AUTONOMOUS
    assert project.enabled_backends == ()


@pytest.mark.parametrize(
    "root",
    ["relative/dir", "\\rooted", "C:relative", "\\\\server\\share\\dir", "C:\\", "C:\\a\\..\\b"],
)
def test_project_root_must_be_a_specific_local_folder(root: str) -> None:
    with pytest.raises(ValidationError):
        Project(name="x", root_path=root)


# Runs


def test_unreported_usage_is_unknown_not_zero() -> None:
    usage = make_run().usage
    assert (usage.input_tokens, usage.output_tokens, usage.estimated_cost_usd) == (None, None, None)


def test_negative_usage_is_rejected() -> None:
    with pytest.raises(ValidationError):
        Usage(input_tokens=-1)
    with pytest.raises(ValidationError):
        Usage(estimated_cost_usd=Decimal("-0.01"))


def test_run_finish_time_must_match_status() -> None:
    now = utc_now()
    with pytest.raises(ValidationError, match="running run"):
        make_run(finished_at=now)
    with pytest.raises(ValidationError, match="needs a finish time"):
        make_run(status=RunStatus.SUCCEEDED)
    with pytest.raises(ValidationError, match="before it starts"):
        make_run(status=RunStatus.SUCCEEDED, started_at=now, finished_at=now - timedelta(seconds=1))


def test_failure_details_accompany_only_failed_runs() -> None:
    now = utc_now() + timedelta(seconds=1)
    failure = FailureInfo(category=FailureCategory.TIMEOUT, message="too slow")
    failed = make_run(status=RunStatus.FAILED, finished_at=now, failure=failure)
    assert failed.failure == failure
    with pytest.raises(ValidationError, match="failure details"):
        make_run(status=RunStatus.FAILED, finished_at=now)
    with pytest.raises(ValidationError, match="failure details"):
        make_run(status=RunStatus.SUCCEEDED, finished_at=now, failure=failure)


def test_naive_timestamps_are_rejected() -> None:
    with pytest.raises(ValidationError, match="timezone"):
        make_run(started_at=datetime(2026, 1, 1))  # noqa: DTZ001


# Evidence


@pytest.mark.parametrize(
    ("expected", "actual", "passed"),
    [(0, 0, True), (0, 1, False), (2, 2, True), (0, None, False)],
)
def test_check_passes_only_on_the_expected_exit_code(
    expected: int, actual: int | None, passed: bool
) -> None:
    result = CheckResult(
        run_id=RunId("run_1"),
        check_id=CheckId("check_1"),
        expected_exit_code=expected,
        exit_code=actual,
    )
    assert result.passed is passed


def test_check_result_cannot_be_told_it_passed() -> None:
    with pytest.raises(ValidationError):
        CheckResult.model_validate(
            {
                "run_id": "run_1",
                "check_id": "check_1",
                "expected_exit_code": 0,
                "exit_code": 1,
                "passed": True,
            }
        )


def test_diff_report_flags_must_refer_to_changed_files() -> None:
    report = DiffReport(
        run_id=RunId("run_1"),
        base_commit="a",
        head_commit="b",
        changed_paths=("a.py",),
        out_of_scope_paths=("a.py",),
    )
    with pytest.raises(ValidationError, match="also be listed"):
        report.evolve(weakened_test_paths=("test_a.py",))


def test_rejected_review_needs_findings() -> None:
    with pytest.raises(ValidationError, match="finding"):
        ReviewResult(
            run_id=RunId("run_1"), reviewer_agent="reviewer", backend_id="ollama", approved=False
        )


# Approvals, memory, agents, events


def test_approval_decision_time_matches_status() -> None:
    approval = Approval(project_id=ProjectId("proj_1"), action=ActionKind.DELETE, summary="rm x")
    assert approval.status is ApprovalStatus.PENDING
    decided = approval.evolve(status=ApprovalStatus.DENIED, decided_at=utc_now())
    assert decided.status is ApprovalStatus.DENIED
    with pytest.raises(ValidationError, match="needs a decision time"):
        approval.evolve(status=ApprovalStatus.APPROVED)
    with pytest.raises(ValidationError, match="pending approval"):
        approval.evolve(decided_at=utc_now())


def test_agent_memory_must_be_traceable_and_starts_unverified() -> None:
    fields: dict[str, Any] = {
        "project_id": ProjectId("proj_1"),
        "kind": MemoryKind.DECISION,
        "title": "Use SQLite",
        "body": "Single user, local.",
        "origin": MemoryOrigin.AGENT,
    }
    with pytest.raises(ValidationError, match="run it came from"):
        MemoryEntry(**fields)
    assert MemoryEntry(**fields, source_run_id=RunId("run_1")).trust is TrustLevel.PROPOSED


def test_agent_is_read_only_unless_told_otherwise() -> None:
    preference = ModelPreference(backend_id="ollama")
    agent = AgentDefinition(
        name="research",
        display_name="Research",
        instructions="Investigate.",
        model_preferences=(preference,),
    )
    assert agent.allowed_actions == {ActionKind.READ}
    with pytest.raises(ValidationError, match="duplicate model preference"):
        agent.evolve(model_preferences=(preference, preference))
    # No preferences means the default routing applies.
    assert agent.evolve(model_preferences=()).model_preferences == ()
    assert str(preference) == "ollama"
    assert str(ModelPreference(backend_id="ollama", model="qwen3.5:4b")) == "ollama:qwen3.5:4b"
    with pytest.raises(ValidationError):
        agent.evolve(name="Not A Slug")
    with pytest.raises(ValidationError, match="needs the 'write' action"):
        agent.evolve(writable_paths=("docs/",))
    with pytest.raises(ValidationError, match="allowed to read"):
        agent.evolve(allowed_actions=frozenset({ActionKind.WRITE}))
    writer = agent.evolve(allowed_actions=frozenset({ActionKind.READ, ActionKind.WRITE}))
    assert writer.can_write and not agent.can_write
    with pytest.raises(ValidationError):
        writer.evolve(writable_paths=("../escape",))


def test_event_types_are_dotted_names_and_payloads_are_json() -> None:
    event = Event(type="task.status_changed", payload={"to": "ready", "n": [1, None]})
    assert Event.model_validate_json(event.model_dump_json()) == event
    with pytest.raises(ValidationError):
        Event(type="changed")
    with pytest.raises(ValidationError):
        Event(type="task.changed", payload={"bad": object()})


# Errors


@pytest.mark.parametrize(
    ("error_type", "category", "retryable"),
    [
        (AuthenticationError, FailureCategory.AUTHENTICATION, False),
        (RateLimitError, FailureCategory.RATE_LIMITED, True),
        (BackendUnavailableError, FailureCategory.UNAVAILABLE, True),
        (ContextTooLargeError, FailureCategory.CONTEXT_TOO_LARGE, False),
        (RefusalError, FailureCategory.REFUSED, False),
        (BackendTimeoutError, FailureCategory.TIMEOUT, True),
    ],
)
def test_backend_errors_carry_retry_information(
    error_type: type[BackendError], category: FailureCategory, retryable: bool
) -> None:
    error = error_type("boom", backend_id="ollama")
    assert (error.category, error.retryable, error.backend_id) == (category, retryable, "ollama")


def test_rate_limit_keeps_the_retry_delay() -> None:
    error = RateLimitError("slow down", backend_id="ollama", retry_after_seconds=12.5)
    assert error.retry_after_seconds == 12.5
