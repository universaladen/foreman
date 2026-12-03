from typing import Any

import pytest
from pydantic import ValidationError

from foreman.domain.base import CheckId, ObjectiveId, ProjectId, TaskId
from foreman.domain.task import CommandCheck, ManualCheck, Task, TaskStatus


def make_task(**overrides: Any) -> Task:
    fields: dict[str, Any] = {
        "project_id": ProjectId("proj_1"),
        "objective_id": ObjectiveId("obj_1"),
        "title": "Add login",
        "description": "Implement the login endpoint",
        "agent": "coding",
        "writes_files": True,
        "file_scope": ("src/auth/",),
        "acceptance_checks": (CommandCheck(description="tests pass", argv=("pytest",)),),
    }
    return Task(**{**fields, **overrides})


def test_new_task_starts_pending_with_unique_id() -> None:
    first, second = make_task(), make_task()
    assert first.status is TaskStatus.PENDING
    assert first.id.startswith("task_")
    assert first.id != second.id


def test_scope_paths_are_normalised_to_forward_slashes() -> None:
    task = make_task(file_scope=("src\\auth\\*.py", "docs/", ".github/workflows/ci.yml"))
    assert task.file_scope == ("src/auth/*.py", "docs/", ".github/workflows/ci.yml")


@pytest.mark.parametrize(
    "path",
    [
        "",
        "/etc/passwd",
        "\\windows",
        "\\\\server\\share",
        "C:\\Windows",
        "C:relative",
        "../outside",
        "src/../../outside",
        "src/./file",
        "src//file",
        ".git/config",
        "sub/.GIT/hooks/pre-commit",
        "GIT~1/config",
        ".git./config",
        ".git /config",
        "src/.. /outside",
        "file.txt:stream",
        "bad\x00name",
    ],
)
def test_unsafe_scope_paths_are_rejected(path: str) -> None:
    with pytest.raises(ValidationError):
        make_task(file_scope=(path,))


def test_writing_task_must_declare_scope() -> None:
    with pytest.raises(ValidationError, match="file scope"):
        make_task(file_scope=())


def test_read_only_task_cannot_declare_scope() -> None:
    with pytest.raises(ValidationError, match="read-only"):
        make_task(writes_files=False)


def test_task_without_acceptance_checks_is_rejected() -> None:
    with pytest.raises(ValidationError):
        make_task(acceptance_checks=())


def test_duplicate_check_ids_are_rejected() -> None:
    check = ManualCheck(id=CheckId("check_1"), description="looks right")
    with pytest.raises(ValidationError, match="duplicate acceptance check"):
        make_task(acceptance_checks=(check, check))


def test_self_and_duplicate_dependencies_are_rejected() -> None:
    with pytest.raises(ValidationError, match="itself"):
        make_task(id=TaskId("task_a"), depends_on=(TaskId("task_a"),))
    with pytest.raises(ValidationError, match="duplicate dependency"):
        make_task(depends_on=(TaskId("task_b"), TaskId("task_b")))


@pytest.mark.parametrize("argv", [(), ("",), ("   ", "-x")])
def test_command_check_needs_a_program(argv: tuple[str, ...]) -> None:
    with pytest.raises(ValidationError):
        CommandCheck(description="x", argv=argv)


def test_checks_survive_a_json_round_trip_with_their_kind() -> None:
    task = make_task(
        acceptance_checks=(
            CommandCheck(description="tests pass", argv=("pytest", "-q")),
            ManualCheck(description="the page looks right"),
        )
    )
    restored = Task.model_validate_json(task.model_dump_json())
    assert restored == task
    assert [type(check) for check in restored.acceptance_checks] == [CommandCheck, ManualCheck]


def test_unknown_fields_are_rejected() -> None:
    with pytest.raises(ValidationError, match="Extra inputs"):
        make_task(is_complete=True)


def test_records_are_immutable() -> None:
    with pytest.raises(ValidationError, match="frozen"):
        make_task().title = "changed"  # type: ignore[misc]


def test_evolve_validates_the_change() -> None:
    task = make_task(max_attempts=2)
    running = task.evolve(status=TaskStatus.RUNNING, attempts=1)
    assert (running.status, running.attempts, running.id) == (TaskStatus.RUNNING, 1, task.id)
    assert task.status is TaskStatus.PENDING
    with pytest.raises(ValidationError, match="attempts exceed"):
        task.evolve(attempts=3)
    with pytest.raises(ValidationError):
        task.evolve(file_scope=("../escape",))


def test_only_final_states_are_terminal() -> None:
    assert {status for status in TaskStatus if status.is_terminal} == {
        TaskStatus.DONE,
        TaskStatus.FAILED,
        TaskStatus.CANCELLED,
    }
