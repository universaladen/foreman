"""Home and History: ask for a change, follow it, take it or send it back."""

from pathlib import Path

import pytest
from desk import (
    Desk,
    desk_fixture,  # noqa: F401
    dismiss,
    press,
    programs_fixture,  # noqa: F401
    qapp_fixture,  # noqa: F401
)
from PySide6.QtWidgets import QTableWidget

from conftest import git, make_repository
from foreman.core.executor import Assignment
from foreman.core.plan import PlanSpec
from foreman.desktop.pages.history import HistoryPage
from foreman.desktop.pages.home import HomePage
from foreman.domain.backend import HealthState, HealthStatus
from foreman.domain.project import Project
from foreman.domain.task import TaskStatus as S
from support import allow, load, read_only_spec, set_value, task_spec


def home(desk: Desk) -> HomePage:
    page = desk.go("home")
    assert isinstance(page, HomePage)
    return page


def history(desk: Desk) -> HistoryPage:
    page = desk.go("history")
    assert isinstance(page, HistoryPage)
    return page


def cell(view: QTableWidget, row: int, column: int) -> str:
    item = view.item(row, column)
    assert item is not None
    return item.text()


def offered(page: HomePage) -> set[str]:
    return {name for name, button in page.buttons.items() if not button.isHidden()}


def value(desk: Desk) -> str:
    return (desk.repo / "app.py").read_text(encoding="utf-8").strip()


def route(desk: Desk, engine: str) -> None:
    routing = desk.app.settings.routing.evolve(default=(engine,))
    desk.app.apply_settings(desk.app.settings.evolve(routing=routing))


def project(desk: Desk) -> Project:
    found = desk.app.add_project(desk.repo)
    allow(desk.app, found.id, "scripted")
    route(desk, "scripted")
    return found


def status(desk: Desk) -> S:
    return desk.app.boards()[-1].tasks[0].status


def ask(desk: Desk, goal: str = "Raise the value") -> None:
    desk.use("home.goal").setText(goal)
    desk.press("home.plan")


def reviewed_work(desk: Desk) -> HomePage:
    """A change asked for on Home, done, checked, and waiting for the person."""
    project(desk)
    home(desk)
    desk.prompts.forms.append(press("start"))
    ask(desk)
    desk.settle()
    assert status(desk) is S.REVIEWING
    return home(desk)


def test_with_no_project_it_says_where_to_begin(desk: Desk) -> None:
    page = home(desk)
    assert page.status.text() == "Add a project to begin"
    assert not page.goal.isEnabled() and offered(page) == set()


def test_adding_a_folder_selects_it(desk: Desk) -> None:
    page = home(desk)
    desk.prompts.folders.extend([None, desk.repo])
    desk.press("home.add")
    assert desk.app.projects() == []
    desk.press("home.add")
    assert desk.use("home.project").currentText() == "project"
    assert page.status.text() == "Nothing here yet" and page.goal.isEnabled()


def test_choosing_a_project_shows_its_work(desk: Desk, tmp_path: Path) -> None:
    load(desk.app, desk.repo, task_spec(title="First"))
    desk.app.add_project(make_repository(tmp_path / "other"))
    page = home(desk)
    combo = desk.use("home.project")
    combo.setCurrentIndex(0)
    assert page.status.text() == "Ready to start" and page.note.text() == "First"
    combo.setCurrentIndex(1)
    assert page.status.text() == "Nothing here yet"


def test_from_a_sentence_to_a_change_in_your_project(desk: Desk) -> None:
    page = reviewed_work(desk)
    assert page.status.text() == "The test passed: value is 2"
    assert "1 file changed: app.py." in page.note.text()
    assert "+VALUE = 2" in page.view.toPlainText()
    assert offered(page) == {"details", "reject", "approve"}
    assert page.buttons["approve"].text() == "Approve and add to my project"
    assert page.goal.text() == "" and value(desk) == "VALUE = 1"

    desk.press("home.approve")

    assert value(desk) == "VALUE = 2" and status(desk) is S.DONE
    assert page.status.text() == "Done. The change is in your project"
    assert offered(page) == set() and desk.prompts.errors == []


def test_discarding_the_plan_starts_nothing(desk: Desk) -> None:
    project(desk)
    page = home(desk)
    desk.prompts.forms.append(press("discard"))
    desk.use("home.goal").setText("Raise the value")
    desk.use("home.goal").returnPressed.emit()
    desk.settle()
    assert page.status.text() == "Nothing here yet" and value(desk) == "VALUE = 1"
    assert page.goal.text() == "Raise the value"


def test_it_asks_for_the_change_before_planning(desk: Desk) -> None:
    project(desk)
    home(desk)
    ask(desk, "   ")
    assert "Type the change" in desk.prompts.errors[-1][1] and not desk.engine.jobs


def test_a_project_is_only_read_once_you_allow_it(desk: Desk) -> None:
    found = desk.app.add_project(desk.repo)
    allow(desk.app, found.id, "scripted")
    route(desk, "claude-code")
    home(desk)

    desk.prompts.confirms.append(False)
    ask(desk)
    assert "claude-code" not in desk.app.projects()[0].enabled_backends and not desk.engine.jobs

    desk.prompts.confirms.append(True)
    desk.prompts.forms.append(press("discard"))
    ask(desk)
    desk.settle()
    assert "claude-code" in desk.app.projects()[0].enabled_backends
    assert "hosted service" in desk.prompts.asked[-1]


@pytest.mark.parametrize(
    ("state", "message"),
    [
        (HealthState.UNREACHABLE, "Ollama isn't running"),
        (HealthState.NOT_INSTALLED, "Ollama is not ready: no model"),
    ],
)
def test_a_local_model_that_is_not_ready_is_explained(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, state: HealthState, message: str
) -> None:
    found = desk.app.add_project(desk.repo)
    allow(desk.app, found.id, "ollama")
    route(desk, "ollama:small")

    async def check(name: str) -> HealthStatus:
        return HealthStatus(backend_id=name, state=state, detail="no model")

    monkeypatch.setattr(desk.app, "check_backend", check)
    home(desk)
    ask(desk)
    desk.settle()
    assert message in desk.prompts.errors[-1][1] and desk.app.boards() == []


def test_a_running_plan_can_be_stopped(desk: Desk) -> None:
    project(desk)
    desk.executor.delay = 60
    page = home(desk)
    ask(desk)
    assert page.status.text() == "Writing a plan..." and offered(page) == {"stop"}
    assert not page.plan_button.isEnabled()
    desk.press("home.stop")
    desk.settle()
    assert page.status.text() == "Nothing here yet"


def test_work_can_be_started_watched_and_stopped(desk: Desk) -> None:
    load(desk.app, desk.repo, task_spec(title="First"))
    route(desk, "scripted")
    desk.executor.delay = 60
    page = home(desk)
    desk.press("home.start")
    desk.wait(lambda: status(desk) is S.RUNNING)
    page.refresh()
    assert page.status.text() == "Working on: First" and offered(page) == {"details", "stop"}
    desk.press("home.stop")
    desk.settle()


def test_sending_work_back_has_it_tried_again(desk: Desk) -> None:
    page = reviewed_work(desk)
    desk.prompts.forms.append(dismiss)
    desk.press("home.reject")
    assert status(desk) is S.REVIEWING

    desk.prompts.forms.append(press("reject", findings="Add a comment"))
    desk.press("home.reject")
    desk.settle()
    assert len(desk.app.task_detail(desk.app.boards()[-1].tasks[0].id).runs) == 2
    assert status(desk) is S.REVIEWING and "reject" in offered(page)


def test_a_command_not_yet_allowed_is_asked_about(desk: Desk) -> None:
    found = project(desk)
    plan = PlanSpec.model_validate({"objective": "x", "task": [task_spec(title="First")]})
    desk.app.create_objective(found.id, plan)
    page = home(desk)
    desk.press("home.start")
    desk.settle()
    page.refresh()
    assert page.status.text() == "Foreman needs your permission"
    assert "app.VALUE" in page.view.toPlainText() and offered(page) == {"details", "allow"}
    desk.prompts.forms.append(press("allow"))
    desk.press("home.allow")
    desk.settle()
    assert status(desk) is S.REVIEWING


def test_a_stopped_task_can_be_tried_again(desk: Desk) -> None:
    def wrong(assignment: Assignment) -> None:
        set_value(assignment.workspace, 3)

    load(desk.app, desk.repo, task_spec(title="First"))
    route(desk, "scripted")
    desk.executor.action = wrong
    page = home(desk)
    desk.press("home.start")
    desk.settle()
    while status(desk) is S.REWORK:
        page.refresh()
        assert page.status.text() == "Ready to try again"
        desk.press("home.start")
        desk.settle()
    assert status(desk) is S.BLOCKED
    page.refresh()
    assert page.status.text() == "Stopped: First" and offered(page) == {"details", "retry"}
    desk.executor.action = lambda assignment: set_value(assignment.workspace, 2)
    desk.press("home.retry")
    desk.settle()
    assert status(desk) is S.REVIEWING


def test_details_opens_the_task_on_the_board(desk: Desk) -> None:
    reviewed_work(desk)
    desk.press("home.details")
    assert desk.window.current.key == "workflow" and desk.window.advanced.isChecked()


def test_earlier_steps_are_approved_before_the_last_adds_everything(desk: Desk) -> None:
    load(
        desk.app,
        desk.repo,
        task_spec("a", title="First"),
        read_only_spec("b", depends_on=["a"], title="Second"),
    )
    route(desk, "scripted")
    page = home(desk)
    desk.press("home.start")
    desk.settle()
    assert page.buttons["approve"].text() == "Approve and continue"
    desk.press("home.approve")
    desk.settle()
    page.refresh()
    assert page.status.text() == "This needs your judgement"
    assert offered(page) == {"details", "reject"} and value(desk) == "VALUE = 1"


def test_approved_work_can_be_added_later_from_home(desk: Desk) -> None:
    reviewed_work(desk)
    desk.app.review_task(desk.app.boards()[-1].tasks[0].id, approved=True)
    page = home(desk)
    assert page.status.text() == "Approved, but not in your project yet"
    assert "your branch main" in page.note.text() and offered(page) == {"add_work"}
    desk.press("home.add_work")
    assert value(desk) == "VALUE = 2"


def test_unsaved_changes_stop_the_adding_and_say_why(desk: Desk) -> None:
    page = reviewed_work(desk)
    (desk.repo / "app.py").write_text("VALUE = 7\n", encoding="utf-8")
    desk.press("home.approve")
    assert "unsaved changes" in desk.prompts.errors[-1][1] and value(desk) == "VALUE = 7"
    assert status(desk) is S.DONE
    assert page.status.text() == "Approved, but not in your project yet"


def test_a_combined_branch_is_reported(desk: Desk) -> None:
    reviewed_work(desk)
    (desk.repo / "notes.txt").write_text("mine\n", encoding="utf-8")
    git(desk.repo, "add", "notes.txt")
    git(desk.repo, "commit", "-q", "-m", "notes")
    desk.press("home.approve")
    assert "has not been tested" in desk.prompts.infos[-1][1] and value(desk) == "VALUE = 2"


# History


def test_history_lists_changes_and_opens_them(desk: Desk) -> None:
    page = history(desk)
    assert not page.empty.isHidden() and not page.add_button.isEnabled()
    load(desk.app, desk.repo, task_spec(title="First"))
    page.refresh()
    table = desk.use("history.list")
    assert page.empty.isHidden() and cell(table, 0, 2) == "Ready to start"
    desk.press("history.open")
    assert desk.window.current.key == "home"
    assert home(desk).status.text() == "Ready to start"


def test_history_reports_and_adds(desk: Desk) -> None:
    reviewed_work(desk)
    desk.app.review_task(desk.app.boards()[-1].tasks[0].id, approved=True)
    page = history(desk)
    assert cell(page.table, 0, 2) == "Not in your project yet"
    desk.prompts.forms.append(dismiss)
    desk.press("history.report")
    assert desk.prompts.shown[-1].windowTitle() == "Report"
    desk.press("history.add_work")
    assert value(desk) == "VALUE = 2" and cell(page.table, 0, 2) == "In your project"
    assert not page.add_button.isEnabled()


# Navigation


def test_advanced_screens_stay_out_of_the_way_until_asked_for(desk: Desk) -> None:
    window = desk.window

    def listed() -> list[str]:
        return [
            window.nav.item(row).text()
            for row in range(window.nav.count())
            if not window.nav.item(row).isHidden()
        ]

    assert listed() == ["Home", "History"]
    desk.press("window.advanced")
    assert listed()[2:] == [
        "Dashboard",
        "Projects",
        "Agents",
        "Models",
        "Workflow",
        "Live activity",
        "Memory",
        "Settings",
    ]
    desk.go("memory")
    desk.press("window.advanced")
    assert listed() == ["Home", "History"] and window.current.key == "home"
    assert window.model.text().startswith(("Model: ", "Engine: "))
