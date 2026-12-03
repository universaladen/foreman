"""Workflow: the board, the detail, and every decision you can make about a task."""

from pathlib import Path

from desk import (
    Desk,
    desk_fixture,  # noqa: F401
    dismiss,
    press,
    programs_fixture,  # noqa: F401
    qapp_fixture,  # noqa: F401
)
from PySide6.QtWidgets import QLabel

from foreman.core.executor import Assignment
from foreman.desktop.pages.workflow import WorkflowPage
from foreman.domain.task import TaskStatus as S
from support import load, set_value, task_spec


def workflow(desk: Desk) -> WorkflowPage:
    page = desk.go("workflow")
    assert isinstance(page, WorkflowPage)
    return page


def pick(desk: Desk, title: str) -> None:
    page = workflow(desk)
    for column in page.lists.values():
        for row in range(column.count()):
            item = column.item(row)
            if item is not None and item.text().startswith(title):
                column.setCurrentItem(item)
                return
    raise AssertionError(f"no task called {title} on the board")


def status(desk: Desk, title: str) -> S:
    return next(t.status for b in desk.app.boards() for t in b.tasks if t.title == title)


def in_column(page: WorkflowPage, name: str) -> list[str]:
    column = page.lists[name]
    return [column.item(i).text().splitlines()[0] for i in range(column.count())]


def run_everything(desk: Desk) -> None:
    desk.press("workflow.run_all")
    desk.settle()


def enabled(page: WorkflowPage) -> set[str]:
    return {name for name, button in page.buttons.items() if button.isEnabled()}


# The board


def test_tasks_sit_in_the_column_for_their_state(desk: Desk) -> None:
    load(
        desk.app,
        desk.repo,
        task_spec("a", title="First"),
        task_spec("b", title="Second", depends_on=["a"]),
    )
    page = workflow(desk)
    assert in_column(page, "Ready") == ["First"] and in_column(page, "Waiting") == ["Second"]
    run_everything(desk)
    assert in_column(page, "Needs you") == ["First"] and in_column(page, "Ready") == []
    desk.app.review_task(desk.app.boards()[0].tasks[0].id, approved=True)
    page.refresh()
    assert in_column(page, "Done") == ["First"] and in_column(page, "Ready") == ["Second"]


def test_there_is_a_helpful_message_before_any_work_exists(desk: Desk) -> None:
    page = workflow(desk)
    assert "no objectives yet" in page.detail.toPlainText()
    assert enabled(page) == set()


def test_choosing_an_objective_shows_its_tasks(desk: Desk) -> None:
    load(desk.app, desk.repo, task_spec("a", title="Alpha"))
    load(desk.app, desk.repo, task_spec("b", title="Beta"))
    page = workflow(desk)
    combo = desk.use("workflow.objective")
    assert combo.count() == 2
    combo.setCurrentIndex(0)
    assert in_column(page, "Ready") == ["Alpha"]
    combo.setCurrentIndex(1)
    assert in_column(page, "Ready") == ["Beta"]


def test_plan_drafts_do_not_clutter_the_board(desk: Desk) -> None:
    desk.prompts.forms.extend([press("start", goal="Raise the value"), press("discard")])
    desk.app.add_project(desk.repo)
    from support import allow

    allow(desk.app, desk.app.projects()[0].id, "scripted")
    desk.go("projects")
    desk.press("projects.draft_plan")
    desk.settle()
    assert workflow(desk).objective.count() == 0


# The detail


def test_selecting_a_task_explains_it_and_offers_only_what_fits(desk: Desk) -> None:
    load(
        desk.app,
        desk.repo,
        task_spec("a", title="First"),
        task_spec("b", title="Second", depends_on=["a"]),
    )
    page = workflow(desk)
    pick(desk, "Second")
    text = page.detail.toPlainText()
    assert "Second" in text and "After: First" in text and "Do b" in text
    assert enabled(page) == {"cancel"}
    pick(desk, "First")
    assert enabled(page) == {"run_task", "cancel"}
    run_everything(desk)
    assert enabled(page) == {"approve", "reject", "cancel"}
    detail = page.detail.toPlainText()
    assert "Waiting for your review" in detail and "app.py" in detail
    assert "Changed app.py" in detail and "scripted" in detail
    assert "value is 2" in detail


# Running


def test_run_ready_tasks_runs_them_all(desk: Desk) -> None:
    load(desk.app, desk.repo, task_spec("a", title="First"))
    workflow(desk)
    run_everything(desk)
    assert status(desk, "First") is S.REVIEWING


def test_run_this_task_runs_only_that_task(desk: Desk) -> None:
    load(
        desk.app,
        desk.repo,
        task_spec("a", title="First"),
        task_spec("b", title="Second", scope=["other.py"]),
    )
    workflow(desk)
    pick(desk, "Second")
    desk.press("workflow.run_task")
    desk.settle()
    assert status(desk, "Second") is S.REVIEWING and status(desk, "First") is S.READY
    assert [a.task.title for a in desk.executor.assignments] == ["Second"]


# Deciding


def test_approving_accepts_the_work_and_unlocks_what_waited_for_it(desk: Desk) -> None:
    load(
        desk.app,
        desk.repo,
        task_spec("a", title="First"),
        task_spec("b", title="Second", depends_on=["a"]),
    )
    page = workflow(desk)
    run_everything(desk)
    pick(desk, "First")
    desk.prompts.forms.append(press("approve"))
    desk.press("workflow.approve")
    assert status(desk, "First") is S.DONE and status(desk, "Second") is S.READY
    assert in_column(page, "Done") == ["First"]
    assert "approve" in desk.prompts.shown[-1].windowTitle().lower()


def test_flagged_changes_need_to_be_accepted_on_purpose(desk: Desk) -> None:
    def stray(assignment: Assignment) -> None:
        set_value(assignment.workspace, 2)
        (assignment.workspace / "extra.txt").write_text("x", encoding="utf-8")

    desk.executor.action = stray
    load(desk.app, desk.repo, task_spec("a", title="First"))
    workflow(desk)
    run_everything(desk)
    pick(desk, "First")
    desk.prompts.forms.append(press("approve"))
    desk.press("workflow.approve")
    assert status(desk, "First") is S.REVIEWING
    assert "Still needed" in desk.prompts.infos[-1][1]
    first = desk.prompts.shown[-1].findChild(QLabel)
    assert first is not None and "FLAGGED: extra.txt" in first.text()
    desk.prompts.forms.append(press("approve", accept_flagged=True))
    desk.press("workflow.approve")
    assert status(desk, "First") is S.DONE


def test_dismissing_the_approval_dialog_changes_nothing(desk: Desk) -> None:
    load(desk.app, desk.repo, task_spec("a", title="First"))
    workflow(desk)
    run_everything(desk)
    pick(desk, "First")
    desk.prompts.forms.append(dismiss)
    desk.press("workflow.approve")
    assert status(desk, "First") is S.REVIEWING


def test_rejecting_sends_the_reason_back_to_the_agent(desk: Desk) -> None:
    load(desk.app, desk.repo, task_spec("a", title="First"))
    workflow(desk)
    run_everything(desk)
    pick(desk, "First")
    desk.prompts.forms.append(press("reject", findings="Use cents, not floats."))
    desk.press("workflow.reject")
    assert status(desk, "First") is S.REWORK
    run_everything(desk)
    assert any("Use cents, not floats." in note for note in desk.executor.assignments[-1].feedback)


def test_rejecting_needs_a_reason(desk: Desk) -> None:
    load(desk.app, desk.repo, task_spec("a", title="First"))
    workflow(desk)
    run_everything(desk)
    pick(desk, "First")
    desk.prompts.forms.append(press("reject", findings="  "))
    desk.press("workflow.reject")
    assert status(desk, "First") is S.REVIEWING
    assert "say why you are rejecting" in desk.prompts.errors[-1][1]


def test_a_check_only_you_can_judge_is_signed_off_from_the_task(desk: Desk) -> None:
    command = task_spec("m")["check"][0]
    load(
        desk.app,
        desk.repo,
        task_spec(
            "m", title="Manual", check=[command, {"description": "looks right", "manual": True}]
        ),
    )
    page = workflow(desk)
    run_everything(desk)
    pick(desk, "Manual")
    assert "signoff" in enabled(page)
    desk.prompts.forms.append(press("approve"))
    desk.press("workflow.approve")
    assert status(desk, "Manual") is S.REVIEWING  # the check is still waiting for you
    desk.prompts.forms.append(press("save", verdict="Approve", note="checked by hand"))
    desk.press("workflow.signoff")
    assert "approved" in page.detail.toPlainText()
    # Your approval was already recorded, so the last missing piece finishes the task.
    assert status(desk, "Manual") is S.DONE


def test_a_task_that_keeps_failing_can_be_retried(desk: Desk) -> None:
    desk.executor.action = lambda assignment: None
    load(desk.app, desk.repo, task_spec("a", title="First"))
    page = workflow(desk)
    run_everything(desk)
    assert status(desk, "First") is S.BLOCKED
    pick(desk, "First")
    assert enabled(page) == {"retry", "cancel"}
    desk.press("workflow.retry")
    assert status(desk, "First") is S.READY


def test_cancelling_asks_first(desk: Desk) -> None:
    load(desk.app, desk.repo, task_spec("a", title="First"))
    workflow(desk)
    pick(desk, "First")
    desk.prompts.confirms.append(False)
    desk.press("workflow.cancel")
    assert status(desk, "First") is S.READY
    desk.prompts.confirms.append(True)
    desk.press("workflow.cancel")
    assert status(desk, "First") is S.CANCELLED
    assert "Cancel 'First'?" in desk.prompts.asked[-1]


def test_actions_without_a_selected_task_say_what_to_do(desk: Desk) -> None:
    load(desk.app, desk.repo, task_spec("a", title="First"))
    page = workflow(desk)
    for button in page.buttons.values():
        button.setEnabled(True)  # as if something were selected
    page.selected = None
    desk.press("workflow.cancel")
    assert desk.prompts.errors[-1][1] == "Select a task first."


# Reports


def test_the_report_for_the_chosen_objective_can_be_saved(desk: Desk, tmp_path: Path) -> None:
    load(desk.app, desk.repo, task_spec("a", title="First"))
    workflow(desk)
    target = tmp_path / "out.md"
    desk.prompts.save_files.append(target)
    desk.prompts.forms.append(press("save"))
    desk.press("workflow.report")
    assert "### 1. First" in target.read_text(encoding="utf-8")


def test_there_is_no_report_before_any_objective(desk: Desk) -> None:
    workflow(desk)
    desk.press("workflow.report")
    assert "no objectives" in desk.prompts.errors[-1][1]
