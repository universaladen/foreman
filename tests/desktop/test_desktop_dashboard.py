"""Dashboard: every control does something real."""

from desk import Desk, desk_fixture, programs_fixture, qapp_fixture  # noqa: F401

from foreman.desktop.pages.dashboard import DashboardPage
from foreman.domain.backend import HealthState, HealthStatus
from foreman.domain.errors import ConfigError
from foreman.domain.task import TaskStatus as S
from support import allow, load, task_spec


def dashboard(desk: Desk) -> DashboardPage:
    page = desk.go("dashboard")
    assert isinstance(page, DashboardPage)
    return page


def only_task(desk: Desk) -> tuple[str, S]:
    (task,) = [t for b in desk.app.boards() for t in b.tasks]
    return task.id, task.status


def test_it_shows_how_much_there_is_and_how_far_it_has_got(desk: Desk) -> None:
    load(desk.app, desk.repo, task_spec("a", title="First"), task_spec("b", depends_on=["a"]))
    desk.app.memory.add(desk.app.projects()[0].name, "decision", "T", "B")
    page = dashboard(desk)
    assert [page.figure[k].text() for k in ("projects", "objectives", "tasks", "notes")] == [
        "1",
        "1",
        "0 of 2",
        "1",
    ]
    assert (page.progress.minimum(), page.progress.maximum(), page.progress.value()) == (0, 2, 0)


def test_run_ready_tasks_works_in_the_background_and_says_what_happened(desk: Desk) -> None:
    load(desk.app, desk.repo, task_spec("a", title="First"))
    page = dashboard(desk)
    desk.press("dashboard.run")
    desk.settle()
    assert only_task(desk)[1] is S.REVIEWING
    assert "1 task(s) were attempted" in desk.prompts.infos[-1][1]
    assert page.waiting.rowCount() == 1
    assert page.waiting.item(0, 0).text() == "First"  # type: ignore[union-attr]
    assert "First" in page.recent.toPlainText()


def test_running_with_nothing_ready_says_so(desk: Desk) -> None:
    dashboard(desk)
    desk.press("dashboard.run")
    desk.settle()
    assert desk.prompts.infos[-1][1] == "No task was ready to run."


def test_a_second_run_is_refused_while_one_is_going(desk: Desk) -> None:
    load(desk.app, desk.repo, task_spec("a"))
    desk.executor.delay = 60
    dashboard(desk)
    desk.press("dashboard.run")
    desk.wait(lambda: desk.executor.running == 1)
    desk.press("dashboard.run")
    assert "already being run" in desk.prompts.infos[-1][1]
    assert len(desk.engine.jobs) == 1
    desk.press("dashboard.stop")
    desk.settle()


def test_stop_is_only_available_during_a_run_and_ends_it(desk: Desk) -> None:
    load(desk.app, desk.repo, task_spec("a"))
    desk.executor.delay = 60
    page = dashboard(desk)
    assert not desk.use("dashboard.stop").isEnabled()
    desk.press("dashboard.run")
    desk.wait(lambda: desk.executor.running == 1)
    desk.wait(lambda: desk.use("dashboard.stop").isEnabled())
    desk.window.poll()  # what the one-second timer does
    assert page.running.rowCount() == 1
    desk.press("dashboard.stop")
    desk.settle()
    assert desk.window.message.text() == "Run tasks: stopped"
    assert desk.prompts.errors == []
    assert not desk.use("dashboard.stop").isEnabled()


def test_checking_engines_reports_each_one_and_survives_one_that_fails(
    desk: Desk, monkeypatch: object
) -> None:
    async def claude(*_args: object, **_kwargs: object) -> HealthStatus:
        return HealthStatus(backend_id="claude-code", state=HealthState.HEALTHY, detail="signed in")

    async def provider(name: str, model: str | None = None) -> HealthStatus:
        if name == "qwen":
            raise ConfigError("set base_url under [providers.qwen] first")
        return HealthStatus(
            backend_id=name, state=HealthState.UNAUTHENTICATED, detail="no API key saved"
        )

    monkeypatch.setattr("foreman.service.app.check_health", claude)  # type: ignore[attr-defined]
    monkeypatch.setattr(desk.app.providers, "check", provider)  # type: ignore[attr-defined]
    page = dashboard(desk)
    assert "press 'Check engines'" in page.system.text()
    desk.press("dashboard.check_engines")
    desk.settle()
    text = page.system.text()
    assert "claude-code: ready" in text
    assert "openai: needs sign-in or a key (no API key saved)" in text
    assert "qwen: not reachable (set base_url under [providers.qwen] first)" in text
    assert "scripted" in text  # the stand-in engine is an engine too
    assert desk.prompts.errors == []


def test_open_in_workflow_goes_to_the_selected_task(desk: Desk) -> None:
    load(desk.app, desk.repo, task_spec("a", title="First"))
    page = dashboard(desk)
    desk.press("dashboard.run")
    desk.settle()
    page.waiting.selectRow(0)
    desk.press("dashboard.open")
    assert desk.window.current.key == "workflow"
    assert desk.window.pages["workflow"].selected == only_task(desk)[0]  # type: ignore[attr-defined]


def test_open_in_workflow_without_a_selection_asks_for_one(desk: Desk) -> None:
    page = dashboard(desk)
    page.waiting.clearSelection()
    desk.press("dashboard.open")
    assert desk.prompts.infos[-1] == ("Dashboard", "Select a task first.")
    assert desk.window.current.key == "dashboard"


def test_problems_with_agent_files_are_shown(desk: Desk) -> None:
    desk.app.dashboard.problems = ("bad.toml: no instructions",)
    page = dashboard(desk)
    assert "Problem: bad.toml: no instructions" in page.system.text()


def test_the_stand_in_engine_needs_no_consent_to_be_listed(desk: Desk) -> None:
    project = desk.app.add_project(desk.repo)
    allow(desk.app, project.id, "scripted")
    assert dashboard(desk).figure["projects"].text() == "1"
