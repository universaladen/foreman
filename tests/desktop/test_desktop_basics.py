"""The pieces every screen rests on: the background engine, dialogs, wording and the window."""

import asyncio
from collections.abc import Iterator
from datetime import timedelta
from unittest.mock import patch

import pytest
from desk import Desk, desk_fixture, programs_fixture, qapp_fixture, wait_for  # noqa: F401
from PySide6.QtWidgets import QApplication, QPushButton

from foreman.core.plan import PlanSpec
from foreman.desktop.engine import Engine
from foreman.desktop.format import BOARD, clock, describe, duration, event_line, status_label
from foreman.desktop.forms import Action, Check, Choice, FormDialog, Number, Text
from foreman.desktop.pages.dashboard import DashboardPage
from foreman.desktop.plan_text import plan_text
from foreman.domain.errors import ConflictError
from foreman.domain.events import Event
from foreman.domain.task import TaskStatus

# The engine thread


@pytest.fixture
def engine(qapp: QApplication) -> Iterator[Engine]:
    found = Engine()
    yield found
    found.stop()


def test_background_work_returns_its_result_to_the_caller(
    qapp: QApplication, engine: Engine
) -> None:
    results: list[object] = []
    changes: list[int] = []
    engine.changed.connect(lambda: changes.append(len(engine.jobs)))

    async def work() -> int:
        await asyncio.sleep(0.01)
        return 42

    engine.run("answer", work, results.append, lambda error: results.append(error))
    assert engine.busy("answer") and engine.busy() and not engine.busy("other")
    wait_for(qapp, lambda: bool(results))
    assert results == [42]
    assert not engine.busy() and changes == [1, 0]


def test_a_failure_is_handed_back_not_raised(qapp: QApplication, engine: Engine) -> None:
    errors: list[BaseException] = []

    async def work() -> None:
        raise ConflictError("no good")

    engine.run("bad", work, lambda _result: None, errors.append)
    wait_for(qapp, lambda: bool(errors))
    assert isinstance(errors[0], ConflictError) and str(errors[0]) == "no good"


def test_work_can_be_cancelled(qapp: QApplication, engine: Engine) -> None:
    errors: list[BaseException] = []

    async def work() -> None:
        await asyncio.sleep(60)

    job = engine.run("slow", work, lambda _result: None, errors.append)
    wait_for(qapp, lambda: job.active)
    job.cancel()
    wait_for(qapp, lambda: bool(errors))
    assert isinstance(errors[0], asyncio.CancelledError)
    assert not job.active


def test_stopping_cancels_work_and_can_be_repeated(qapp: QApplication) -> None:
    engine = Engine()

    async def work() -> None:
        await asyncio.sleep(60)

    job = engine.run("slow", work, lambda _result: None, lambda _error: None)
    engine.stop()
    engine.stop()
    assert job.future is not None and job.future.cancelled()
    assert not engine._thread.is_alive()


# Dialogs


def test_a_form_can_be_filled_in_and_pressed(qapp: QApplication) -> None:
    dialog = FormDialog(
        "Everything",
        [
            Text("line", "Line", "start"),
            Text("many", "Many", "a\nb", multiline=True),
            Text("secret", "Secret", secret=True),
            Choice("pick", "Pick", ["one", "two"], "two"),
            Check("tick", "Tick", True),
            Number("count", "Count", 3, 1, 9),
        ],
        [Action("go", "Go", primary=True), Action("other", "Other")],
        intro="Hello",
        document="read this",
    )
    assert dialog.result_key is None
    assert [dialog.value(n) for n in ("line", "many", "pick", "tick", "count")] == [
        "start",
        "a\nb",
        "two",
        True,
        3,
    ]
    entries: dict[str, str | bool] = {
        "line": "x",
        "many": "y\nz",
        "secret": "s",
        "pick": "one",
        "tick": False,
    }
    for name, value in entries.items():
        dialog.set(name, value)
    dialog.set("count", 7)
    assert [dialog.text(n) for n in ("line", "many", "secret", "pick")] == ["x", "y\nz", "s", "one"]
    assert dialog.value("tick") is False and dialog.value("count") == 7
    assert dialog.text("count") == "7"
    assert dialog.widgets["document"].toPlainText() == "read this"  # type: ignore[attr-defined]
    dialog.press("other")
    assert dialog.result_key == "other"


def test_a_dialog_can_be_dismissed_and_can_hide_cancel(qapp: QApplication) -> None:
    dialog = FormDialog("Ask", actions=[Action("ok", "OK")])
    dialog.findChild(QPushButton, "dialog.cancel").click()  # type: ignore[union-attr]
    assert dialog.result_key is None
    viewer = FormDialog("View", actions=[Action("close", "Close")], show_cancel=False)
    assert viewer.findChild(QPushButton, "dialog.cancel") is None


# Wording


def test_every_task_status_has_a_column_and_a_label() -> None:
    placed = [status for _, statuses in BOARD for status in statuses]
    assert sorted(placed) == sorted(TaskStatus) and len(placed) == len(set(placed))
    assert all(status_label(status) for status in TaskStatus)


@pytest.mark.parametrize(
    ("span", "text"),
    [(5, "5s"), (65, "1m 5s"), (3700, "1h 1m"), (-3, "0s"), (timedelta(seconds=125), "2m 5s")],
)
def test_durations_are_short_and_plain(span: float | timedelta, text: str) -> None:
    assert duration(span) == text


@pytest.mark.parametrize(
    ("kind", "payload", "tone", "words"),
    [
        ("run.started", {"attempt": 2, "backend": "ollama"}, "info", "attempt 2 started on ollama"),
        ("run.finished", {"status": "succeeded"}, "good", "attempt succeeded"),
        ("run.finished", {"status": "failed"}, "bad", "attempt failed"),
        ("engine.session", {"model": "m", "resumed": True}, "info", "using m (resumed)"),
        ("engine.message", {"text": "a  b\nc"}, "muted", "says: a b c"),
        ("engine.tool", {"name": "Edit", "target": "x.py"}, "info", "Edit x.py"),
        ("engine.denied", {"name": "Write", "target": "y"}, "bad", "blocked: Write y"),
        ("engine.retry", {"error": "busy", "attempt": 2}, "warn", "retrying after busy (try 2)"),
        ("engine.notice", {"text": "careful"}, "warn", "careful"),
        ("check.recorded", {"passed": True}, "good", "check passed"),
        ("check.recorded", {"passed": False}, "bad", "check failed"),
        ("review.recorded", {"approved": True}, "good", "review approved"),
        ("review.recorded", {"approved": False}, "warn", "review rejected"),
        ("task.status_changed", {"to": "done"}, "good", "now done"),
        (
            "task.status_changed",
            {"to": "blocked", "detail": "no tries"},
            "bad",
            "now blocked - no tries",
        ),
        ("task.status_changed", {"to": "running"}, "info", "now running"),
        ("task.integrated", {}, "good", "accepted into the integration branch"),
        ("task.cancel_requested", {}, "warn", "stop requested"),
        ("memory.recalled", {"titles": ["A", "B"]}, "muted", "given notes: A, B"),
        ("project.added", {"name": "shop"}, "info", "project added: shop"),
        ("objective.created", {"tasks": 3}, "info", "objective created with 3 task(s)"),
        ("diff.recorded", {"changed": 2}, "muted", "changes recorded: 2 file(s)"),
        ("something.new", {"a": 1, "b": ""}, "muted", "something.new a=1"),
    ],
)
def test_events_are_described_in_plain_words(
    kind: str, payload: dict[str, object], tone: str, words: str
) -> None:
    assert describe(Event(type=kind, payload=payload)) == (tone, words)


def test_event_lines_name_the_task_and_drop_control_characters() -> None:
    event = Event(type="engine.message", payload={"text": "hello\x1b[2J"})
    _, line = event_line(event, "Round totals")
    assert line.startswith(clock(event.occurred_at)) and "Round totals" in line
    assert "\x1b" not in line


def test_a_plan_is_shown_with_every_command_it_will_run() -> None:
    plan = PlanSpec.model_validate(
        {
            "objective": "Do it",
            "task": [
                {
                    "key": "a",
                    "title": "First",
                    "description": "x",
                    "writes": True,
                    "scope": ["app.py"],
                    "check": [{"description": "works", "run": ["python", "-c", "pass"]}],
                },
                {
                    "key": "b",
                    "title": "Second",
                    "description": "y",
                    "agent": "reviewer",
                    "writes": False,
                    "depends_on": ["a"],
                    "check": [
                        {"description": "judge", "manual": True},
                        {"description": "words", "mentions": ["Verdict"]},
                        {"description": "plan", "plan": True},
                    ],
                },
            ],
        }
    )
    text = plan_text(plan)
    assert "RUNS python -c pass" in text and "may change app.py" in text
    assert "[reviewer, read-only]" in text and "after: a" in text
    assert "you confirm" in text and "must mention ['Verdict']" in text and "valid plan" in text


# The window


def test_home_and_history_come_before_the_screens_of_the_brief(desk: Desk) -> None:
    window = desk.window
    names = [window.nav.item(row).text() for row in range(window.nav.count())]
    assert names == [
        "Home",
        "History",
        "Dashboard",
        "Projects",
        "Agents",
        "Models",
        "Workflow",
        "Live activity",
        "Memory",
        "Settings",
    ]
    assert list(window.pages) == [
        "home",
        "history",
        "dashboard",
        "projects",
        "agents",
        "models",
        "workflow",
        "activity",
        "memory",
        "settings",
    ]


def test_the_window_cannot_be_made_too_small_to_use(desk: Desk) -> None:
    desk.window.resize(300, 200)
    assert (desk.window.minimumWidth(), desk.window.minimumHeight()) == (1000, 640)


def test_going_to_a_screen_shows_it(desk: Desk) -> None:
    desk.go("memory")
    assert desk.window.current.key == "memory" and desk.window.nav.currentRow() == 8


def test_the_window_notices_changes_made_elsewhere(desk: Desk) -> None:
    dashboard = desk.go("dashboard")
    desk.window._seen = -1
    with patch.object(dashboard, "refresh", wraps=dashboard.refresh) as refresh:
        desk.window.poll()
        desk.window.poll()
        assert refresh.call_count == 1  # nothing changed the second time
        desk.app.add_project(desk.repo)  # as another program might
        desk.window.poll()
        assert refresh.call_count == 2
    assert isinstance(dashboard, DashboardPage) and dashboard.figure["projects"].text() == "1"


def test_the_status_bar_shows_messages_and_work_in_progress(desk: Desk) -> None:
    desk.window.ctx.say("Hello")
    assert desk.window.message.text() == "Hello"

    async def work() -> None:
        await asyncio.sleep(60)

    job = desk.engine.run("Slow thing", work, lambda _r: None, lambda _e: None)
    desk.wait(lambda: desk.window.busy.text() != "")
    assert desk.window.busy.text() == "Working: Slow thing"
    job.cancel()
    desk.wait(lambda: desk.window.busy.text() == "")


def test_closing_the_window_stops_the_background_thread(desk: Desk) -> None:
    desk.window.close()
    assert not desk.engine._thread.is_alive()


def test_a_refusal_becomes_a_message_and_a_bug_does_not_crash(desk: Desk) -> None:
    ctx = desk.window.ctx

    def refused() -> None:
        raise ConflictError("that is not allowed")

    def broken() -> None:
        raise RuntimeError("secret details")

    ctx.guard(refused, "Try")()
    ctx.guard(broken, "Try")()
    assert desk.prompts.errors[0] == ("Try", "that is not allowed")
    assert desk.prompts.errors[1] == ("Try", "Something went wrong. Details are in the log file.")


def test_background_failures_and_stops_are_reported(desk: Desk) -> None:
    ctx = desk.window.ctx

    async def refused() -> None:
        raise ConflictError("nope")

    async def slow() -> None:
        await asyncio.sleep(60)

    ctx.run_async("Refused work", refused)
    desk.settle()
    assert desk.prompts.errors == [("Refused work", "nope")]
    assert desk.window.message.text() == "Refused work: failed"
    job = ctx.run_async("Slow work", slow)
    desk.wait(lambda: job.active)
    job.cancel()
    desk.settle()
    assert desk.window.message.text() == "Slow work: stopped" and len(desk.prompts.errors) == 1


# Looks


def test_secondary_text_stays_readable_in_both_light_and_dark(qapp: QApplication) -> None:
    from PySide6.QtGui import QColor, QPalette

    from foreman.desktop.theme import muted_color

    def luminance(color: QColor) -> float:
        def channel(value: float) -> float:
            return value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4

        r, g, b = (channel(c) for c in (color.redF(), color.greenF(), color.blueF()))
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    def contrast(a: str, b: str) -> float:
        high, low = sorted((luminance(QColor(a)), luminance(QColor(b))), reverse=True)
        return (high + 0.05) / (low + 0.05)

    for text, ground in (("#ffffff", "#202020"), ("#000000", "#efefef")):
        palette = QPalette()
        palette.setColor(QPalette.ColorRole.WindowText, QColor(text))
        palette.setColor(QPalette.ColorRole.Window, QColor(ground))
        muted = muted_color(palette)
        assert muted not in (text, ground)
        assert contrast(muted, ground) >= 4.5  # fainter than the text, yet legible (WCAG AA)
