"""The safety controls in the desktop app: approvals, rollback, sandbox and the log."""

import sqlite3
from pathlib import Path

from desk import (
    Desk,
    desk_fixture,  # noqa: F401
    dismiss,
    press,
    programs_fixture,  # noqa: F401
    qapp_fixture,  # noqa: F401
)

from foreman.core.plan import PlanSpec
from foreman.desktop.pages.projects import ProjectsPage
from foreman.desktop.pages.workflow import WorkflowPage
from foreman.domain.safety import ApprovalStatus
from foreman.domain.task import TaskStatus as S
from support import allow, load, task_spec


def workflow(desk: Desk) -> WorkflowPage:
    page = desk.go("workflow")
    assert isinstance(page, WorkflowPage)
    return page


def projects(desk: Desk) -> ProjectsPage:
    page = desk.go("projects")
    assert isinstance(page, ProjectsPage)
    return page


def pick(desk: Desk, title: str) -> WorkflowPage:
    page = workflow(desk)
    for column in page.lists.values():
        for row in range(column.count()):
            item = column.item(row)
            if item is not None and item.text().startswith(title):
                column.setCurrentItem(item)
                return page
    raise AssertionError(f"no task called {title}")


def status(desk: Desk) -> S:
    return desk.app.boards()[0].tasks[0].status


def waiting_task(desk: Desk) -> WorkflowPage:
    """A task paused because its command has not been allowed."""
    project = desk.app.add_project(desk.repo)
    allow(desk.app, project.id, "scripted")
    plan = PlanSpec.model_validate({"objective": "x", "task": [task_spec(title="First")]})
    desk.app.create_objective(project.id, plan)
    workflow(desk)
    desk.press("workflow.run_all")
    desk.settle()
    assert status(desk) is S.AWAITING_APPROVAL
    return pick(desk, "First")


def test_a_waiting_task_shows_the_command_and_can_be_allowed(desk: Desk) -> None:
    page = waiting_task(desk)
    assert "Waiting for you to allow" in page.detail.toPlainText()
    assert {n for n, b in page.buttons.items() if b.isEnabled()} == {"allow", "refuse", "cancel"}
    desk.prompts.forms.append(press("allow"))
    desk.press("workflow.allow")
    desk.settle()
    assert status(desk) is S.REVIEWING
    shown = desk.prompts.shown[-1].document_text()
    assert "run " in shown and "import app" in shown


def test_closing_the_allow_dialog_allows_nothing(desk: Desk) -> None:
    waiting_task(desk)
    desk.prompts.forms.append(dismiss)
    desk.press("workflow.allow")
    desk.settle()
    assert status(desk) is S.AWAITING_APPROVAL and len(desk.app.approvals()) == 1


def test_refusing_asks_and_blocks_the_task(desk: Desk) -> None:
    waiting_task(desk)
    desk.prompts.confirms.append(False)
    desk.press("workflow.refuse")
    assert status(desk) is S.AWAITING_APPROVAL
    desk.prompts.confirms.append(True)
    desk.press("workflow.refuse")
    desk.settle()
    assert status(desk) is S.BLOCKED


def accepted(desk: Desk) -> WorkflowPage:
    load(desk.app, desk.repo, task_spec(title="First"))
    workflow(desk)
    desk.press("workflow.run_all")
    desk.settle()
    desk.app.review_task(desk.app.boards()[0].tasks[0].id, approved=True)
    return pick(desk, "First")


def test_accepted_work_can_be_rolled_back_after_seeing_what_will_happen(desk: Desk) -> None:
    page = accepted(desk)
    assert page.buttons["rollback"].isEnabled()
    desk.prompts.forms.append(dismiss)
    desk.press("workflow.rollback")
    assert status(desk) is S.DONE
    shown = desk.prompts.shown[-1].document_text()
    assert "integration branch back to" in shown and "First" in shown
    desk.prompts.forms.append(press("rollback"))
    desk.press("workflow.rollback")
    assert status(desk) is S.READY and desk.window.message.text() == "Rolled back"


def test_allowed_commands_can_be_seen_and_withdrawn(desk: Desk) -> None:
    load(desk.app, desk.repo, task_spec())
    projects(desk)
    desk.prompts.forms.append(dismiss)
    desk.press("projects.commands")
    assert len(desk.app.granted_commands(desk.app.projects()[0].name)) == 1
    desk.prompts.forms.append(press("revoke"))
    desk.press("projects.commands")
    assert desk.app.granted_commands(desk.app.projects()[0].name) == []
    assert desk.app.approvals(pending_only=False)[0].status is ApprovalStatus.REVOKED
    desk.press("projects.commands")
    assert desk.prompts.infos[-1][1] == "No command is allowed for this project yet."


def test_a_sandbox_can_be_set_and_removed(desk: Desk) -> None:
    desk.app.add_project(desk.repo)
    projects(desk)
    desk.prompts.forms.append(press("save", image="python:3.12-slim"))
    desk.press("projects.sandbox")
    assert desk.app.projects()[0].sandbox_image == "python:3.12-slim"
    desk.prompts.forms.append(press("save", image="  "))
    desk.press("projects.sandbox")
    assert desk.app.projects()[0].sandbox_image is None
    desk.prompts.forms.append(press("save", image="--privileged"))
    desk.press("projects.sandbox")
    assert "not a Docker image name" in desk.prompts.errors[-1][1]


def test_the_activity_log_can_be_checked(desk: Desk, repo: Path) -> None:
    desk.app.add_project(repo)
    desk.go("settings")
    desk.press("settings.verify_log")
    assert desk.prompts.infos[-1][1].startswith("Intact:")
    connection = sqlite3.connect(desk.paths.database)
    connection.execute("DROP TRIGGER events_no_update")
    connection.execute("UPDATE events SET data = '{}'")
    connection.commit()
    connection.close()
    desk.press("settings.verify_log")
    assert "was altered" in desk.prompts.errors[-1][1]
