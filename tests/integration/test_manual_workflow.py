"""Tasks done by hand, end to end, with real git repositories and real checks."""

import asyncio
from pathlib import Path

import pytest

from conftest import PYTHON, git, make_repository
from foreman.config.paths import AppPaths
from foreman.domain.base import TaskId
from foreman.domain.errors import ConflictError, NotFoundError, WorkspaceError
from foreman.domain.run import RunStatus
from foreman.domain.task import TaskStatus as S
from foreman.service.app import Foreman, TaskDetail
from foreman.workspace.worktrees import integration_branch, task_branch
from support import load, read_only_spec, set_value, task_spec, tasks_by_title


def start(app: Foreman, task_id: TaskId) -> Path:
    workspace = app.start_task(task_id).workspace
    assert workspace is not None
    return workspace


def submit(app: Foreman, task_id: TaskId) -> TaskDetail:
    return asyncio.run(app.submit_task(task_id))


def accepted(app: Foreman, repo: Path, task_id: TaskId, path: str = "app.py") -> str:
    task = app.task_detail(task_id).task
    return git(repo, "show", f"{integration_branch(task.objective_id)}:{path}")


def user_state(repo: Path) -> tuple[str, str, str]:
    return (
        git(repo, "rev-parse", "main"),
        git(repo, "status", "--porcelain"),
        (repo / "app.py").read_text(encoding="utf-8"),
    )


def test_verified_work_is_integrated_without_touching_the_checkout(
    app: Foreman, repo: Path
) -> None:
    (task,) = load(app, repo, task_spec()).tasks
    assert task.status is S.READY
    before = user_state(repo)

    workspace = start(app, task.id)
    assert workspace != repo
    set_value(workspace, 2)
    detail = submit(app, task.id)
    assert detail.task.status is S.REVIEWING
    assert detail.blockers == ("awaiting review",)
    assert accepted(app, repo, task.id) == "VALUE = 1"

    detail = app.review_task(task.id, approved=True)
    assert detail.task.status is S.DONE
    assert detail.workspace is None
    assert accepted(app, repo, task.id) == "VALUE = 2"
    assert user_state(repo) == before
    types = [event.type for _, event in app.events(task_reference=task.id)]
    for expected in (
        "task.created",
        "run.started",
        "diff.recorded",
        "check.recorded",
        "review.recorded",
        "task.integrated",
    ):
        assert expected in types


def test_checks_see_only_committed_files_and_leave_no_trace(app: Foreman, repo: Path) -> None:
    script = (
        "import pathlib, sys; "
        "pathlib.Path('artifact.txt').write_text('x'); "
        "sys.exit(1 if pathlib.Path('ignored.txt').exists() else 0)"
    )
    check = {"description": "clean copy", "run": [PYTHON, "-c", script]}
    (task,) = load(app, repo, task_spec(check=[check])).tasks
    workspace = start(app, task.id)
    set_value(workspace, 2)
    (workspace / "ignored.txt").write_text("local only", encoding="utf-8")

    detail = submit(app, task.id)
    assert detail.task.status is S.REVIEWING
    assert detail.evidence is not None and detail.evidence.diff is not None
    assert detail.evidence.diff.changed_paths == ("app.py",)
    assert not (workspace / "artifact.txt").exists()
    assert (workspace / "ignored.txt").exists()
    assert not list(app.paths.worktrees.glob("*.verify"))


def test_failed_checks_cause_rework_then_blocking_then_retry(app: Foreman, repo: Path) -> None:
    (task,) = load(app, repo, task_spec()).tasks
    for attempt, expected in enumerate((S.REWORK, S.REWORK, S.BLOCKED), start=1):
        workspace = start(app, task.id)
        set_value(workspace, 10 + attempt)
        detail = submit(app, task.id)
        assert detail.task.status is expected
        assert "value is 2" in detail.task.status_detail

    retried = app.retry_task(task.id)
    assert (retried.status, retried.attempts, retried.max_attempts) == (S.READY, 3, 6)
    workspace = start(app, task.id)
    assert (workspace / "app.py").read_text(encoding="utf-8") == "VALUE = 13\n"
    set_value(workspace, 2)
    submit(app, task.id)
    assert app.review_task(task.id, approved=True).task.status is S.DONE
    assert [run.attempt for run in app.task_detail(task.id).runs] == [1, 2, 3, 4]


@pytest.mark.parametrize("flag", ["scope", "deleted test", "nothing"])
def test_flagged_changes_need_explicit_acceptance(app: Foreman, repo: Path, flag: str) -> None:
    check = {"description": "always", "run": [PYTHON, "-c", "pass"]}
    scope = ["app.py", "tests/"]
    (task,) = load(app, repo, task_spec(scope=scope, check=[check])).tasks
    workspace = start(app, task.id)
    if flag == "scope":
        set_value(workspace, 2)
        (workspace / "extra.py").write_text("x = 1\n", encoding="utf-8")
    elif flag == "deleted test":
        (workspace / "tests" / "test_app.py").unlink()
    submit(app, task.id)

    detail = app.review_task(task.id, approved=True)
    assert detail.task.status is S.REVIEWING
    assert detail.blockers
    detail = app.review_task(task.id, approved=True, accept_flagged=True)
    assert detail.task.status is S.DONE


def test_manual_checks_and_review_can_come_in_either_order(app: Foreman, repo: Path) -> None:
    checks = [{"description": "one", "manual": True}, {"description": "two", "manual": True}]
    (task,) = load(app, repo, task_spec(check=checks)).tasks
    set_value(start(app, task.id), 2)
    first, second = (check.id for check in submit(app, task.id).task.acceptance_checks)

    assert app.sign_off(task.id, first, approved=True).task.status is S.REVIEWING
    assert app.review_task(task.id, approved=True).task.status is S.REVIEWING
    with pytest.raises(NotFoundError):
        app.sign_off(task.id, "check_", approved=True)
    with pytest.raises(NotFoundError):
        app.sign_off(task.id, "nope", approved=True)
    assert app.sign_off(task.id, second, approved=True).task.status is S.DONE


def test_rejections_send_the_task_back(app: Foreman, repo: Path) -> None:
    (task,) = load(app, repo, read_only_spec()).tasks
    start(app, task.id)
    detail = submit(app, task.id)
    check = detail.task.acceptance_checks[0].id
    detail = app.sign_off(task.id, check, approved=False, note="no")
    assert detail.task.status is S.REWORK

    start(app, task.id)
    submit(app, task.id)
    with pytest.raises(ConflictError, match="say why"):
        app.review_task(task.id, approved=False)
    detail = app.review_task(task.id, approved=False, findings=("too vague",))
    assert detail.task.status is S.REWORK
    assert "too vague" in detail.task.status_detail


def test_read_only_changes_are_flagged_and_never_integrated(app: Foreman, repo: Path) -> None:
    (task,) = load(app, repo, read_only_spec()).tasks
    workspace = start(app, task.id)
    set_value(workspace, 99)
    detail = submit(app, task.id)
    app.sign_off(task.id, detail.task.acceptance_checks[0].id, approved=True)
    detail = app.review_task(task.id, approved=True)
    assert detail.task.status is S.REVIEWING
    detail = app.review_task(task.id, approved=True, accept_flagged=True)
    assert detail.task.status is S.DONE
    assert accepted(app, repo, task.id) == "VALUE = 1"


def test_a_reader_starts_each_attempt_from_accepted_work(app: Foreman, repo: Path) -> None:
    (task,) = load(app, repo, read_only_spec()).tasks
    set_value(start(app, task.id), 99)
    submit(app, task.id)
    app.review_task(task.id, approved=False, findings=("it changed files",))

    workspace = start(app, task.id)
    assert (workspace / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"
    detail = submit(app, task.id)
    assert detail.evidence is not None and detail.evidence.diff is not None
    assert detail.evidence.diff.changed_paths == ()


def test_each_state_change_is_logged_once(app: Foreman, repo: Path) -> None:
    load(app, repo, task_spec("a"), task_spec("b", depends_on=["a"]), read_only_spec("c"))
    changes = [e for _, e in app.events(limit=100) if e.type == "task.status_changed"]
    assert [(e.payload["from"], e.payload["to"]) for e in changes] == [("pending", "ready")] * 2


def test_dependents_build_on_accepted_work(app: Foreman, repo: Path) -> None:
    check = {"description": "always", "run": [PYTHON, "-c", "pass"]}
    first, second = load(
        app,
        repo,
        task_spec("first", check=[check]),
        task_spec("second", depends_on=["first"], check=[check], scope=["second.txt"]),
    ).tasks
    assert second.status is S.PENDING
    with pytest.raises(ConflictError, match="is pending"):
        app.start_task(second.id)

    set_value(start(app, first.id), 2)
    submit(app, first.id)
    app.review_task(first.id, approved=True)

    workspace = start(app, second.id)
    assert (workspace / "app.py").read_text(encoding="utf-8") == "VALUE = 2\n"
    (workspace / "second.txt").write_text("done", encoding="utf-8")
    submit(app, second.id)
    assert app.review_task(second.id, approved=True).task.status is S.DONE
    assert accepted(app, repo, second.id, "second.txt") == "done"


def test_one_writer_at_a_time_but_readers_are_free(app: Foreman, repo: Path) -> None:
    load(app, repo, task_spec("a"), task_spec("b"), read_only_spec("c"))
    tasks = tasks_by_title(app)
    start(app, tasks["Task a"].id)
    with pytest.raises(ConflictError, match="not accepted yet"):
        app.start_task(tasks["Task b"].id)
    start(app, tasks["Task c"].id)


def test_stalled_task_picks_up_work_accepted_meanwhile(app: Foreman, repo: Path) -> None:
    check = {"description": "always", "run": [PYTHON, "-c", "pass"]}
    load(
        app,
        repo,
        task_spec("a", scope=["a.txt"], check=[check]),
        task_spec("b", scope=["b.txt"], check=[check]),
    )
    a, b = (tasks_by_title(app)[title].id for title in ("Task a", "Task b"))
    # Block a through repeated failure, leaving unfinished work in its worktree.
    for _ in range(3):
        workspace = start(app, a)
        (workspace / "a.txt").write_text("partial", encoding="utf-8")
        submit(app, a)
        app.review_task(a, approved=False, findings=("no",))
    assert app.task_detail(a).task.status is S.BLOCKED

    (start(app, b) / "b.txt").write_text("b", encoding="utf-8")
    submit(app, b)
    app.review_task(b, approved=True)

    app.retry_task(a)
    workspace = start(app, a)
    assert (workspace / "a.txt").read_text(encoding="utf-8") == "partial"
    assert (workspace / "b.txt").read_text(encoding="utf-8") == "b"
    detail = submit(app, a)
    assert detail.evidence is not None and detail.evidence.diff is not None
    assert detail.evidence.diff.changed_paths == ("a.txt",)
    assert app.review_task(a, approved=True).task.status is S.DONE


def test_conflicting_accepted_work_blocks_the_task(app: Foreman, repo: Path) -> None:
    check = {"description": "always", "run": [PYTHON, "-c", "pass"]}
    load(app, repo, task_spec("a", check=[check]), task_spec("b", check=[check]))
    a, b = (tasks_by_title(app)[title].id for title in ("Task a", "Task b"))
    for _ in range(3):
        set_value(start(app, a), 7)
        submit(app, a)
        app.review_task(a, approved=False, findings=("no",))
    set_value(start(app, b), 8)
    submit(app, b)
    app.review_task(b, approved=True)

    app.retry_task(a)
    with pytest.raises(WorkspaceError, match="conflicts"):
        app.start_task(a)
    detail = app.task_detail(a)
    assert detail.task.status is S.BLOCKED
    assert detail.workspace is not None
    assert git(detail.workspace, "status", "--porcelain") == ""


def test_integration_branch_in_use_is_not_moved(app: Foreman, repo: Path) -> None:
    (task,) = load(app, repo, task_spec()).tasks
    set_value(start(app, task.id), 2)
    submit(app, task.id)
    git(repo, "checkout", "-q", integration_branch(task.objective_id))
    with pytest.raises(ConflictError, match="checked out"):
        app.review_task(task.id, approved=True)
    assert app.task_detail(task.id).task.status is S.REVIEWING
    git(repo, "checkout", "-q", "main")
    # Recovery completes work that was approved but could not be accepted.
    (recovered,) = asyncio.run(app.recover())
    assert recovered.status is S.DONE


def test_work_verified_against_old_code_must_be_redone(app: Foreman, repo: Path) -> None:
    (task,) = load(app, repo, task_spec()).tasks
    set_value(start(app, task.id), 2)
    submit(app, task.id)
    # Someone else advances the integration branch after verification.
    branch = integration_branch(task.objective_id)
    git(repo, "checkout", "-q", branch)
    git(repo, "commit", "-q", "--allow-empty", "-m", "unrelated")
    git(repo, "checkout", "-q", "main")
    detail = app.review_task(task.id, approved=True)
    assert detail.task.status is S.REWORK
    assert "run it again" in detail.task.status_detail


def test_cancelling_blocks_dependents(app: Foreman, repo: Path) -> None:
    load(app, repo, task_spec("a"), task_spec("b", depends_on=["a"]))
    a, b = (tasks_by_title(app)[title].id for title in ("Task a", "Task b"))
    workspace = start(app, a)
    assert app.cancel_task(a).status is S.CANCELLED
    assert app.task_detail(a).runs[0].status is RunStatus.CANCELLED
    assert app.task_detail(b).task.status is S.BLOCKED
    assert workspace.exists()
    app.retry_task(b)
    assert app.task_detail(b).task.status is S.BLOCKED
    assert app.cancel_task(b).status is S.CANCELLED
    with pytest.raises(ConflictError):
        app.cancel_task(b)


def test_checkout_outside_the_branch_is_refused(app: Foreman, repo: Path) -> None:
    (task,) = load(app, repo, task_spec()).tasks
    workspace = start(app, task.id)
    git(workspace, "checkout", "-q", "--detach")
    with pytest.raises(WorkspaceError, match="stay on branch"):
        submit(app, task.id)
    assert app.task_detail(task.id).task.status is S.RUNNING
    git(workspace, "checkout", "-q", task_branch(app.task_detail(task.id).task))
    set_value(workspace, 2)
    assert submit(app, task.id).task.status is S.REVIEWING


def test_redirected_git_pointer_is_refused(app: Foreman, repo: Path, tmp_path: Path) -> None:
    (task,) = load(app, repo, task_spec()).tasks
    workspace = start(app, task.id)
    evil = tmp_path / "evil"
    evil.mkdir()
    # Git hides this file, and Windows will not overwrite a hidden file in place.
    (workspace / ".git").unlink()
    (workspace / ".git").write_text(f"gitdir: {evil}\n", encoding="utf-8")
    with pytest.raises(WorkspaceError, match="does not point back"):
        submit(app, task.id)
    (workspace / ".git").unlink()
    with pytest.raises(WorkspaceError, match="no worktree"):
        submit(app, task.id)


def test_repository_hooks_do_not_run(app: Foreman, repo: Path, tmp_path: Path) -> None:
    marker = tmp_path / "hook-ran"
    for name in ("pre-commit", "post-checkout", "post-commit", "reference-transaction"):
        hook = repo / ".git" / "hooks" / name
        hook.write_text(f"#!/bin/sh\necho x >> '{marker.as_posix()}'\n", encoding="ascii")
    (task,) = load(app, repo, task_spec()).tasks
    set_value(start(app, task.id), 2)
    submit(app, task.id)
    assert app.review_task(task.id, approved=True).task.status is S.DONE
    assert not marker.exists()


def test_dirty_worktree_is_kept_after_completion(app: Foreman, repo: Path) -> None:
    (task,) = load(app, repo, task_spec()).tasks
    workspace = start(app, task.id)
    set_value(workspace, 2)
    submit(app, task.id)
    (workspace / "notes.txt").write_text("written during review", encoding="utf-8")
    detail = app.review_task(task.id, approved=True)
    assert detail.task.status is S.DONE
    assert (workspace / "notes.txt").exists()
    assert accepted(app, repo, task.id) == "VALUE = 2"


def test_data_survives_restart(repo: Path, paths: AppPaths) -> None:
    with Foreman.open(paths) as first:
        (task,) = load(first, repo, task_spec()).tasks
        set_value(start(first, task.id), 2)
    with Foreman.open(paths) as second:
        assert second.task_detail(task.id).task.status is S.RUNNING
        assert submit(second, task.id).task.status is S.REVIEWING


@pytest.mark.parametrize("kind", ["plain", "empty", "subfolder", "missing"])
def test_only_repository_roots_with_commits_are_projects(
    app: Foreman, repo: Path, tmp_path: Path, kind: str
) -> None:
    folder = tmp_path / kind
    if kind == "subfolder":
        folder = repo / "tests"
    elif kind != "missing":
        folder.mkdir()
    if kind == "empty":
        git(folder, "init", "-q")
    with pytest.raises(WorkspaceError):
        app.add_project(folder)


def test_project_registration_rules(app: Foreman, repo: Path) -> None:
    project = app.add_project(repo, "shop")
    assert (project.name, project.root_path) == ("shop", str(repo))
    with pytest.raises(ConflictError):
        app.add_project(repo)
    inside = make_repository(app.paths.root / "inner")
    with pytest.raises(ConflictError, match="data folder"):
        app.add_project(inside)
