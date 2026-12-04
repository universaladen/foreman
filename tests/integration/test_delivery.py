"""Adding accepted work to the user's own branch: when it happens, and when it is refused."""

import asyncio
from pathlib import Path
from typing import Any

import pytest

from conftest import git
from foreman.core.executor import Assignment
from foreman.core.scheduler import Scheduler
from foreman.domain.errors import ConflictError
from foreman.domain.task import TaskStatus
from foreman.service.app import Foreman, ObjectiveBoard
from foreman.service.delivery import DeliveryState
from support import ScriptedExecutor, load, read_only_spec, set_value, task_spec


def work(app: Foreman, executor: ScriptedExecutor) -> None:
    asyncio.run(Scheduler(app._orchestrator, [executor]).run_until_idle())


def worked(app: Foreman, repo: Path, *specs: dict[str, Any]) -> ObjectiveBoard:
    """An objective whose first task has been done and checked, awaiting review."""
    board = load(app, repo, *(specs or (task_spec(),)))
    work(app, ScriptedExecutor())
    return board


def accepted(app: Foreman, repo: Path) -> ObjectiveBoard:
    board = worked(app, repo)
    app.review_task(board.tasks[0].id, approved=True)
    return board


def value(repo: Path) -> str:
    return (repo / "app.py").read_text(encoding="utf-8").strip()


def commit(repo: Path, name: str, text: str) -> None:
    (repo / name).write_text(text, encoding="utf-8")
    git(repo, "add", name)
    git(repo, "commit", "-q", "-m", f"change {name}")


def test_reviewing_shows_the_change_before_anything_is_added(app: Foreman, repo: Path) -> None:
    board = worked(app, repo)
    assert app.delivery.status(board.objective.id).state is DeliveryState.UNFINISHED
    changes = app.delivery.task_changes(board.tasks[0].id)
    assert changes.files == ("app.py",) and "+VALUE = 2" in changes.diff and not changes.cut
    assert app.delivery.preview(board.tasks[0].id) == changes
    assert value(repo) == "VALUE = 1"


def test_unfinished_work_is_not_added(app: Foreman, repo: Path) -> None:
    board = worked(app, repo)
    with pytest.raises(ConflictError, match="not finished"):
        app.delivery.add_to_project(board.objective.id)
    assert value(repo) == "VALUE = 1"


def test_accepted_work_is_added_when_asked(app: Foreman, repo: Path) -> None:
    board = accepted(app, repo)
    before = git(repo, "rev-parse", "HEAD")
    waiting = app.delivery.status(board.objective.id)
    assert waiting.state is DeliveryState.WAITING and waiting.branch == "main"
    assert waiting.changes.files == ("app.py",) and value(repo) == "VALUE = 1"

    added = app.delivery.add_to_project(board.objective.id)

    assert value(repo) == "VALUE = 2" and git(repo, "status", "--porcelain") == ""
    assert (added.branch, added.previous, added.combined) == ("main", before, False)
    assert git(repo, "rev-parse", f"refs/foreman/before-add/{board.objective.id}") == before
    assert app.delivery.status(board.objective.id).state is DeliveryState.ADDED
    assert app.events(limit=1)[-1][1].type == "objective.added_to_project"
    with pytest.raises(ConflictError, match="already has this work"):
        app.delivery.add_to_project(board.objective.id)


def test_a_branch_that_moved_on_is_merged_and_says_so(app: Foreman, repo: Path) -> None:
    board = accepted(app, repo)
    commit(repo, "notes.txt", "mine\n")

    added = app.delivery.add_to_project(board.objective.id)

    assert added.combined and value(repo) == "VALUE = 2"
    assert (repo / "notes.txt").read_text(encoding="utf-8") == "mine\n"
    assert git(repo, "status", "--porcelain") == ""


def test_conflicting_changes_leave_the_project_as_it_was(app: Foreman, repo: Path) -> None:
    board = accepted(app, repo)
    commit(repo, "app.py", "VALUE = 9\n")
    before = git(repo, "rev-parse", "HEAD")

    with pytest.raises(ConflictError, match=r"conflict in app\.py"):
        app.delivery.add_to_project(board.objective.id)

    assert git(repo, "rev-parse", "HEAD") == before and value(repo) == "VALUE = 9"
    assert git(repo, "status", "--porcelain") == ""


def test_unsaved_changes_are_never_touched(app: Foreman, repo: Path) -> None:
    board = accepted(app, repo)
    (repo / "app.py").write_text("VALUE = 5\n", encoding="utf-8")
    with pytest.raises(ConflictError, match=r"unsaved changes \(app\.py\)"):
        app.delivery.add_to_project(board.objective.id)
    assert value(repo) == "VALUE = 5"


def test_an_untracked_file_in_the_way_is_never_overwritten(app: Foreman, repo: Path) -> None:
    def both(assignment: Assignment) -> None:
        (assignment.workspace / "extra.py").write_text("theirs", encoding="utf-8")
        set_value(assignment.workspace, 2)

    board = load(app, repo, task_spec(scope=["app.py", "extra.py"]))
    work(app, ScriptedExecutor(both))
    app.review_task(board.tasks[0].id, approved=True)
    (repo / "extra.py").write_text("mine\n", encoding="utf-8")

    with pytest.raises(ConflictError, match="left as it was"):
        app.delivery.add_to_project(board.objective.id)

    assert (repo / "extra.py").read_text(encoding="utf-8") == "mine\n"
    assert value(repo) == "VALUE = 1"


@pytest.mark.parametrize(
    ("switch", "message"),
    [
        (("checkout", "-q", "--detach"), "not on a branch"),
        (("checkout", "-q", "-b", "foreman/mine"), "Foreman's branch"),
    ],
)
def test_it_needs_one_of_your_own_branches(
    app: Foreman, repo: Path, switch: tuple[str, ...], message: str
) -> None:
    board = accepted(app, repo)
    git(repo, *switch)
    with pytest.raises(ConflictError, match=message):
        app.delivery.add_to_project(board.objective.id)
    assert value(repo) == "VALUE = 1"


def test_an_unfinished_merge_is_left_alone(app: Foreman, repo: Path) -> None:
    board = accepted(app, repo)
    (repo / ".git" / "MERGE_HEAD").write_text(git(repo, "rev-parse", "HEAD") + "\n")
    with pytest.raises(ConflictError, match="merge is unfinished"):
        app.delivery.add_to_project(board.objective.id)


def test_a_branch_without_the_starting_commit_is_refused(app: Foreman, repo: Path) -> None:
    git(repo, "branch", "old")
    commit(repo, "later.txt", "later\n")
    board = accepted(app, repo)
    git(repo, "checkout", "-q", "old")

    with pytest.raises(ConflictError, match="does not contain the commit"):
        app.delivery.add_to_project(board.objective.id)

    assert not (repo / "later.txt").exists() and value(repo) == "VALUE = 1"


def test_work_that_changed_nothing_has_nothing_to_add(app: Foreman, repo: Path) -> None:
    board = load(app, repo, read_only_spec())
    silent = ScriptedExecutor(lambda _assignment: None)
    work(app, silent)
    task = app.boards()[0].tasks[0]
    app.sign_off(task.id, task.acceptance_checks[0].id, approved=True)
    app.review_task(task.id, approved=True)
    assert app.boards()[0].tasks[0].status is TaskStatus.DONE
    assert app.delivery.status(board.objective.id).state is DeliveryState.NOTHING
    with pytest.raises(ConflictError, match="changed no files"):
        app.delivery.add_to_project(board.objective.id)


def test_running_one_objective_leaves_the_others_alone(app: Foreman, repo: Path) -> None:
    first = load(app, repo, task_spec("a"))
    second = load(app, repo, task_spec("b"))
    scheduler = Scheduler(app._orchestrator, [ScriptedExecutor()])

    asyncio.run(scheduler.run_until_idle(objective=second.objective.id))

    states = {b.objective.id: b.tasks[0].status for b in app.boards()}
    assert states[first.objective.id] is TaskStatus.READY
    assert states[second.objective.id] is TaskStatus.REVIEWING
