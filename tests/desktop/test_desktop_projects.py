"""Projects: adding, consent, loading and drafting plans, and reports."""

from pathlib import Path

from desk import (
    PLAN_REPLY,
    Desk,
    desk_fixture,  # noqa: F401
    dismiss,
    press,
    programs_fixture,  # noqa: F401
    qapp_fixture,  # noqa: F401
)
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel

from conftest import make_repository
from foreman.desktop.pages.projects import ProjectsPage
from foreman.domain.task import TaskStatus as S
from support import allow, load, task_spec

PLAN_FILE = """\
objective = "Raise the value"

[[task]]
key = "raise"
title = "Raise the value"
description = "Set VALUE to 2"
agent = "coding"
writes = true
scope = ["app.py"]

[[task.check]]
description = "value is 2"
run = ["python", "-c", "import app; assert app.VALUE == 2"]
"""


def projects(desk: Desk) -> ProjectsPage:
    page = desk.go("projects")
    assert isinstance(page, ProjectsPage)
    return page


def real_objectives(desk: Desk) -> list[str]:
    return [
        b.objective.text for b in desk.app.boards() if not b.objective.text.startswith("Plan: ")
    ]


def drafts(desk: Desk) -> list[S]:
    return [
        t.status
        for b in desk.app.boards()
        if b.objective.text.startswith("Plan: ")
        for t in b.tasks
    ]


def with_project(desk: Desk) -> ProjectsPage:
    project = desk.app.add_project(desk.repo)
    allow(desk.app, project.id, "scripted")
    return projects(desk)


# Adding


def test_adding_a_project_registers_and_selects_it(desk: Desk, tmp_path: Path) -> None:
    page = projects(desk)
    other = make_repository(tmp_path / "other")
    desk.prompts.folders.append(other)
    desk.press("projects.add")
    assert [p.root_path for p in desk.app.projects()] == [str(other)]
    assert page.projects.rowCount() == 1 and page.projects.currentRow() == 0
    assert desk.window.message.text().startswith("Added ")


def test_cancelling_the_folder_dialog_adds_nothing(desk: Desk) -> None:
    projects(desk)
    desk.prompts.folders.append(None)
    desk.press("projects.add")
    assert desk.app.projects() == []


def test_a_folder_that_is_not_a_repository_is_refused_with_a_reason(
    desk: Desk, tmp_path: Path
) -> None:
    projects(desk)
    plain = tmp_path / "plain"
    plain.mkdir()
    desk.prompts.folders.append(plain)
    desk.press("projects.add")
    assert desk.app.projects() == [] and len(desk.prompts.errors) == 1


# Consent


def test_ticking_an_engine_allows_it_and_unticking_withdraws_it(desk: Desk) -> None:
    page = with_project(desk)
    box = desk.use("projects.consent")
    row = next(i for i in range(box.count()) if box.item(i).text() == "ollama")
    box.item(row).setCheckState(Qt.CheckState.Checked)
    assert "ollama" in desk.app.projects()[0].enabled_backends
    box.item(row).setCheckState(Qt.CheckState.Unchecked)
    assert "ollama" not in desk.app.projects()[0].enabled_backends
    assert page.consent.count() == len(desk.app.backends())


def test_the_ticks_show_what_the_project_already_allows(desk: Desk) -> None:
    project = desk.app.add_project(desk.repo)
    allow(desk.app, project.id, "ollama")
    page = projects(desk)
    ticked = [
        page.consent.item(i).text()
        for i in range(page.consent.count())
        if page.consent.item(i).checkState() == Qt.CheckState.Checked
    ]
    assert ticked == ["ollama"]


# Plans from files


def test_loading_a_plan_shows_its_commands_and_creates_the_objective(
    desk: Desk, tmp_path: Path
) -> None:
    page = with_project(desk)
    plan = tmp_path / "plan.toml"
    plan.write_text(PLAN_FILE, encoding="utf-8")
    desk.prompts.open_files.append(plan)
    desk.prompts.forms.append(press("load"))
    desk.press("projects.load_plan")
    assert real_objectives(desk) == ["Raise the value"]
    shown = desk.prompts.shown[-1]
    assert "RUNS python -c import app; assert app.VALUE == 2" in shown.document_text()
    intro = shown.findChild(QLabel)
    assert intro is not None and "run on this computer, with your rights" in intro.text()
    assert page.objectives.rowCount() == 1


def test_a_plan_you_do_not_confirm_is_not_loaded(desk: Desk, tmp_path: Path) -> None:
    with_project(desk)
    plan = tmp_path / "plan.toml"
    plan.write_text(PLAN_FILE, encoding="utf-8")
    desk.prompts.open_files.append(plan)
    desk.prompts.forms.append(dismiss)
    desk.press("projects.load_plan")
    assert real_objectives(desk) == []


def test_a_broken_plan_file_is_reported_and_nothing_is_loaded(desk: Desk, tmp_path: Path) -> None:
    with_project(desk)
    plan = tmp_path / "plan.toml"
    plan.write_text("objective = [", encoding="utf-8")
    desk.prompts.open_files.append(plan)
    desk.press("projects.load_plan")
    assert real_objectives(desk) == [] and "not valid TOML" in desk.prompts.errors[-1][1]


def test_loading_needs_a_project_and_a_file(desk: Desk) -> None:
    projects(desk)
    desk.press("projects.load_plan")
    assert desk.prompts.errors[-1][1] == "Add or select a project first."
    with_project(desk)
    desk.prompts.open_files.append(None)
    desk.press("projects.load_plan")
    assert real_objectives(desk) == []


# Drafting


def draft(desk: Desk, *after_start: object) -> None:
    desk.prompts.forms.append(press("start", goal="Raise the value"))
    for script in after_start:
        desk.prompts.forms.append(script)  # type: ignore[arg-type]
    desk.press("projects.draft_plan")
    desk.settle()


def test_a_drafted_plan_can_be_loaded_straight_away(desk: Desk) -> None:
    with_project(desk)
    draft(desk, press("load"))
    assert real_objectives(desk) == ["Raise the value"]
    assert drafts(desk) == [S.DONE]
    review = desk.prompts.shown[-1]
    assert review.windowTitle() == "Review the drafted plan"
    assert desk.executor.assignments[0].task.agent == "project-manager"
    assert "Raise the value" in desk.executor.assignments[0].task.description


def test_a_drafted_plan_can_be_saved_to_a_file_instead(desk: Desk, tmp_path: Path) -> None:
    with_project(desk)
    target = tmp_path / "saved.toml"
    desk.prompts.save_files.append(target)
    draft(desk, press("save"))
    assert real_objectives(desk) == [] and drafts(desk) == [S.DONE]
    assert target.read_text(encoding="utf-8") == PLAN_REPLY.split("```toml\n")[1].split("```")[0]


def test_a_drafted_plan_is_discarded_if_you_decline_or_save_nowhere(
    desk: Desk,
) -> None:
    with_project(desk)
    draft(desk, press("discard"))
    assert real_objectives(desk) == [] and drafts(desk) == [S.CANCELLED]
    draft(desk, dismiss)
    desk.prompts.save_files.append(None)
    draft(desk, press("save"))
    assert real_objectives(desk) == [] and drafts(desk) == [S.CANCELLED] * 3


def test_drafting_needs_a_goal(desk: Desk) -> None:
    with_project(desk)
    desk.prompts.forms.append(press("start", goal="   "))
    desk.press("projects.draft_plan")
    assert desk.prompts.errors[-1][1] == "Say what you want done."
    assert desk.engine.jobs == {} and drafts(desk) == []


def test_drafting_before_allowing_an_engine_says_what_to_do(desk: Desk) -> None:
    desk.app.add_project(desk.repo)
    projects(desk)
    draft(desk)
    assert "has not allowed an engine" in desk.prompts.errors[-1][1]
    assert real_objectives(desk) == [] and drafts(desk) == [S.CANCELLED]


# Reports


def test_a_report_can_be_read_and_saved(desk: Desk, tmp_path: Path) -> None:
    page = with_project(desk)
    load(desk.app, desk.repo, task_spec("a", title="First"))
    page.refresh()
    page.objectives.selectRow(0)
    target = tmp_path / "report.md"
    desk.prompts.save_files.append(target)
    desk.prompts.forms.append(press("save"))
    desk.press("projects.report")
    text = target.read_text(encoding="utf-8")
    assert text.startswith("# Improve the app") and "### 1. First" in text
    assert "0 of 1 tasks done" in text


def test_a_report_needs_an_objective(desk: Desk) -> None:
    with_project(desk)
    desk.press("projects.report")
    assert desk.prompts.errors[-1][1] == "Select an objective first."
