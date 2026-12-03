"""Live activity, Memory and Settings."""

import tomllib

from desk import (
    Desk,
    desk_fixture,  # noqa: F401
    dismiss,
    press,
    programs_fixture,  # noqa: F401
    qapp_fixture,  # noqa: F401
)
from PySide6.QtWidgets import QLabel

from conftest import CHECK_VALUE, PYTHON
from foreman.desktop.pages.activity import EVERYTHING, PROBLEMS, SELECTED, ActivityPage
from foreman.desktop.pages.memory import MemoryPage
from foreman.desktop.pages.settings import SettingsPage
from foreman.domain.base import RunId
from foreman.domain.memory import MemoryEntry, MemoryKind, MemoryOrigin, TrustLevel
from foreman.domain.task import TaskStatus as S
from support import load, task_spec

# Live activity


def activity(desk: Desk) -> ActivityPage:
    page = desk.go("activity")
    assert isinstance(page, ActivityPage)
    return page


def lines(page: ActivityPage) -> list[str]:
    return [line for line in page.log.toPlainText().splitlines() if line.strip()]


def start_by_hand(desk: Desk, title: str = "First") -> str:
    load(desk.app, desk.repo, task_spec("a", title=title))
    task = next(t for b in desk.app.boards() for t in b.tasks if t.title == title)
    desk.app.start_task(task.id)
    return task.id


def test_the_log_shows_what_happened_in_plain_words(desk: Desk) -> None:
    load(desk.app, desk.repo, task_spec("a", title="First"))
    desk.go("dashboard")
    desk.press("dashboard.run")
    desk.settle()
    page = activity(desk)
    text = page.log.toPlainText()
    assert "objective created with 1 task(s)" in text
    assert "First  attempt 1 started on scripted" in text
    assert "First  check passed" in text and "First  now reviewing" in text


def test_new_events_are_added_without_repeating_the_old_ones(desk: Desk) -> None:
    page = activity(desk)
    before = len(lines(page))
    desk.app.add_project(desk.repo)
    page.refresh()
    page.refresh()
    assert len(lines(page)) == before + 1


def test_running_work_is_listed_and_can_be_stopped(desk: Desk) -> None:
    task_id = start_by_hand(desk)
    page = activity(desk)
    assert page.running.rowCount() == 1 and page.running.item(0, 2).text() == "by hand"  # type: ignore[union-attr]
    page.running.selectRow(0)
    desk.press("activity.stop")
    assert desk.app.task_detail(task_id).task.status is S.CANCELLED
    assert page.running.rowCount() == 0
    assert "now cancelled - cancelled by you" in page.log.toPlainText()


def test_stopping_needs_a_running_task_selected(desk: Desk) -> None:
    page = activity(desk)
    desk.press("activity.stop")
    assert desk.prompts.errors[-1][1] == "Select a running task first."
    assert page.running.rowCount() == 0


def test_problems_only_hides_the_good_news(desk: Desk) -> None:
    desk.executor.action = lambda assignment: None
    load(desk.app, desk.repo, task_spec("a", title="First"))
    desk.go("dashboard")
    desk.press("dashboard.run")
    desk.settle()
    page = activity(desk)
    everything = lines(page)
    mode = desk.use("activity.filter")
    mode.setCurrentText(PROBLEMS)
    problems = lines(page)
    assert 0 < len(problems) < len(everything)
    assert len(problems) == 4  # three failed checks, then the task is blocked
    assert all("check failed" in x or "now blocked" in x for x in problems)
    assert not any("check passed" in x for x in problems)
    mode.setCurrentText(EVERYTHING)
    assert lines(page) == everything


def test_one_task_can_be_followed_on_its_own(desk: Desk) -> None:
    first = start_by_hand(desk, "First")
    load(desk.app, desk.repo, task_spec("b", title="Second", scope=["other.py"]))
    page = activity(desk)
    page.running.selectRow(0)
    mode = desk.use("activity.filter")
    mode.setCurrentText(SELECTED)
    own = lines(page)
    assert own and all("First" in line for line in own)
    assert desk.app.task_detail(first).task.title == "First"
    assert not any("Second" in line for line in own)


def test_following_keeps_the_newest_line_in_view_unless_you_scroll_away(desk: Desk) -> None:
    load(desk.app, desk.repo, *[task_spec(f"t{n}", title=f"Task {n}") for n in range(60)])
    page = activity(desk)
    desk.window.resize(1200, 700)
    desk.window.show()
    desk.qapp.processEvents()
    page.refresh()
    bar = page.log.verticalScrollBar()
    assert bar.maximum() > 0 and bar.value() == bar.maximum()
    follow = desk.use("activity.follow")
    follow.setChecked(False)
    bar.setValue(0)
    load(desk.app, desk.repo, task_spec("late", title="Late"))
    page.refresh()
    assert bar.value() == 0
    follow.setChecked(True)
    assert bar.value() == bar.maximum()
    desk.window.hide()


def checked_so_far(desk: Desk) -> bool:
    """Is the first task being checked, with at least one check already recorded?"""
    task = desk.app.boards()[0].tasks[0]
    detail = desk.app.task_detail(task.id)
    return (
        detail.task.status is S.VERIFYING
        and detail.evidence is not None
        and bool(detail.evidence.checks)
    )


def test_check_output_is_visible_while_a_task_is_being_checked(desk: Desk) -> None:
    slow = [PYTHON, "-c", "import time; time.sleep(8)"]
    say = [PYTHON, "-c", "print('hello from check one')"]
    load(
        desk.app,
        desk.repo,
        task_spec(
            "a",
            title="First",
            check=[
                {"description": "one", "run": say},
                {"description": "two", "run": list(CHECK_VALUE)},
                {"description": "three", "run": slow},
            ],
        ),
    )
    page = activity(desk)
    desk.go("dashboard")
    desk.press("dashboard.run")
    desk.wait(lambda: checked_so_far(desk), timeout=40)
    page.refresh()
    page.running.selectRow(0)
    assert "hello from check one" in page.output.toPlainText()
    desk.settle()


# Memory


def memory(desk: Desk) -> MemoryPage:
    page = desk.go("memory")
    assert isinstance(page, MemoryPage)
    return page


def titles(page: MemoryPage) -> list[str]:
    return [page.notes.item(r, 0).text() for r in range(page.notes.rowCount())]  # type: ignore[union-attr]


def test_with_no_project_there_is_nothing_to_show(desk: Desk) -> None:
    page = memory(desk)
    assert "Add a project first" in page.detail.toPlainText()
    desk.press("memory.add")
    assert desk.prompts.errors[-1][1] == "Add a project first."


def test_notes_are_listed_and_the_first_is_opened(desk: Desk, tmp_path: object) -> None:
    project = desk.app.add_project(desk.repo)
    desk.app.memory.add(project.name, "decision", "Money is cents", "Never use floats.")
    page = memory(desk)
    assert titles(page) == ["Money is cents"]
    assert (
        "Never use floats." in page.detail.toPlainText() and "from you" in page.detail.toPlainText()
    )


def test_each_project_has_its_own_notes(desk: Desk, tmp_path: object) -> None:
    from pathlib import Path

    from conftest import make_repository

    first = desk.app.add_project(desk.repo, "alpha")
    second = desk.app.add_project(make_repository(Path(str(tmp_path)) / "beta"), "beta")
    desk.app.memory.add(first.name, "decision", "Alpha note", "a")
    desk.app.memory.add(second.name, "decision", "Beta note", "b")
    page = memory(desk)
    combo = desk.use("memory.project")
    combo.setCurrentText("alpha")
    assert titles(page) == ["Alpha note"]
    combo.setCurrentText("beta")
    assert titles(page) == ["Beta note"]


def test_notes_can_be_filtered_by_kind_and_searched(desk: Desk) -> None:
    project = desk.app.add_project(desk.repo)
    desk.app.memory.add(project.name, "decision", "Money is cents", "Use integer cents.")
    desk.app.memory.add(project.name, "lesson", "Retries", "Back off on failure.")
    page = memory(desk)
    assert sorted(titles(page)) == ["Money is cents", "Retries"]
    kind = desk.use("memory.kind")
    kind.setCurrentText("Lesson")
    assert titles(page) == ["Retries"]
    kind.setCurrentText("All kinds")
    page.query.setText("integer cents")
    desk.press("memory.search")
    assert titles(page) == ["Money is cents"]
    page.query.setText("zzz unrelated")
    page.query.returnPressed.emit()
    assert titles(page) == []
    assert "Select a note." in page.detail.toPlainText()


def test_adding_a_note_records_it_as_yours(desk: Desk) -> None:
    project = desk.app.add_project(desk.repo)
    page = memory(desk)
    desk.prompts.forms.append(
        press("add", kind="architecture", title="Layers", body="The service owns I/O.")
    )
    desk.press("memory.add")
    (entry,) = desk.app.memory.entries(project.name)
    assert (entry.kind, entry.trust, entry.origin) == (
        MemoryKind.ARCHITECTURE,
        TrustLevel.APPROVED,
        MemoryOrigin.USER,
    )
    assert titles(page) == ["Layers"]
    desk.prompts.forms.append(dismiss)
    desk.press("memory.add")
    assert len(desk.app.memory.entries(project.name)) == 1


def test_a_proposed_note_can_be_approved(desk: Desk) -> None:
    project = desk.app.add_project(desk.repo)
    proposed = MemoryEntry(
        project_id=project.id,
        kind=MemoryKind.LESSON,
        title="Maybe true",
        body="An agent thinks so.",
        origin=MemoryOrigin.AGENT,
        source_run_id=RunId("run_1"),
    )
    with desk.app._database.transaction() as session:
        session.add_memory(proposed)
    page = memory(desk)
    assert page.notes.item(0, 2).text() == "proposed"  # type: ignore[union-attr]
    desk.press("memory.approve")
    assert desk.app.memory.show(proposed.id).trust is TrustLevel.APPROVED
    assert page.notes.item(0, 2).text() == "approved"  # type: ignore[union-attr]


def test_forgetting_asks_first(desk: Desk) -> None:
    project = desk.app.add_project(desk.repo)
    desk.app.memory.add(project.name, "decision", "Money is cents", "x")
    page = memory(desk)
    desk.prompts.confirms.append(False)
    desk.press("memory.forget")
    assert titles(page) == ["Money is cents"]
    desk.prompts.confirms.append(True)
    desk.press("memory.forget")
    assert titles(page) == [] and desk.app.memory.entries(project.name) == []


def test_note_buttons_need_a_note(desk: Desk) -> None:
    desk.app.add_project(desk.repo)
    memory(desk)
    desk.press("memory.approve")
    assert desk.prompts.errors[-1][1] == "Select a note first."


# Settings


def settings(desk: Desk) -> SettingsPage:
    page = desk.go("settings")
    assert isinstance(page, SettingsPage)
    return page


def test_it_shows_the_saved_settings(desk: Desk) -> None:
    desk.paths.config_file.write_text("[limits]\ntask_max_attempts = 7\n", encoding="utf-8")
    page = settings(desk)
    assert page.attempts.value() == 7 and page.parallel.value() == 2
    assert page.routing.toPlainText() == "claude-code"


def test_saving_writes_the_file_and_takes_effect_at_once(desk: Desk) -> None:
    page = settings(desk)
    page.parallel.setValue(5)
    page.attempts.setValue(4)
    page.memory_on.setChecked(False)
    page.budget.setValue(1500)
    page.routing.setPlainText("ollama:qwen3.5:4b\n\n claude-code ")
    page.claude_model.setText("sonnet")
    page.level.setCurrentText("DEBUG")
    desk.press("settings.save")
    saved = tomllib.loads(desk.paths.config_file.read_text(encoding="utf-8"))
    assert saved["limits"] == {"max_parallel_runs": 5, "task_max_attempts": 4}
    assert saved["memory"] == {"enabled": False, "budget_chars": 1500}
    assert saved["routing"] == {"default": ["ollama:qwen3.5:4b", "claude-code"]}
    assert saved["claude"] == {"model": "sonnet"} and saved["logging"] == {"level": "DEBUG"}
    assert desk.app.settings.limits.max_parallel_runs == 5
    assert desk.app._orchestrator.limits.task_max_attempts == 4
    assert desk.window.message.text().startswith("Saved to ")


def test_settings_that_are_not_valid_are_refused_and_the_file_is_untouched(desk: Desk) -> None:
    desk.paths.config_file.write_text("[limits]\ntask_max_attempts = 7\n", encoding="utf-8")
    page = settings(desk)
    page.routing.setPlainText("   ")
    desk.press("settings.save")
    assert "not valid" in desk.prompts.errors[-1][1]
    assert desk.paths.config_file.read_text(encoding="utf-8") == "[limits]\ntask_max_attempts = 7\n"
    assert desk.app.settings.limits.task_max_attempts == 3


def test_reverting_puts_back_what_is_saved(desk: Desk) -> None:
    page = settings(desk)
    page.parallel.setValue(9)
    page.routing.setPlainText("something-else")
    desk.press("settings.revert")
    assert page.parallel.value() == 2 and page.routing.toPlainText() == "claude-code"


def test_the_data_and_log_folders_can_be_opened(desk: Desk) -> None:
    settings(desk)
    desk.press("settings.open_data")
    desk.press("settings.open_logs")
    assert desk.prompts.revealed == [desk.paths.root, desk.paths.logs]


def test_pages_say_plainly_what_is_not_built_yet(desk: Desk) -> None:
    for key, words in (
        ("settings", "the autonomous level is not available"),
        ("projects", "Milestones and a view of a project's architecture are not built yet"),
        ("activity", "there is no terminal"),
    ):
        page = desk.go(key)
        assert any(words in label.text() for label in page.findChildren(QLabel)), key
