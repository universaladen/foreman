from foreman.core.verifier import inspect_changes
from foreman.domain.base import ObjectiveId, ProjectId, RunId
from foreman.domain.run import TaskRun
from foreman.domain.task import CommandCheck, Task
from foreman.workspace.worktrees import Change


def make(scope: tuple[str, ...], writes: bool = True) -> tuple[Task, TaskRun]:
    task = Task(
        project_id=ProjectId("proj_1"),
        objective_id=ObjectiveId("obj_1"),
        title="t",
        description="d",
        agent="testing",
        writes_files=writes,
        file_scope=scope,
        acceptance_checks=(CommandCheck(description="x", argv=("x",)),),
    )
    run = TaskRun(
        id=RunId("run_1"),
        task_id=task.id,
        attempt=1,
        agent="testing",
        backend_id="b",
        selection_reason="r",
    )
    return task, run


def changes(*paths: str) -> list[Change]:
    return [Change(path, "M", False) for path in paths]


def test_the_agents_own_paths_narrow_what_the_task_allows() -> None:
    task, run = make(("tests/", "app.py"))
    both = changes("tests/test_a.py", "app.py")
    plain = inspect_changes(task, run, "a", "b", both)
    narrowed = inspect_changes(task, run, "a", "b", both, ("tests/**",))
    assert plain.out_of_scope_paths == ()
    assert narrowed.out_of_scope_paths == ("app.py",)


def test_the_task_scope_still_applies_inside_the_agents_paths() -> None:
    task, run = make(("tests/",))
    report = inspect_changes(task, run, "a", "b", changes("docs/x.md", "tests/a.py"), ("**",))
    assert report.out_of_scope_paths == ("docs/x.md",)
