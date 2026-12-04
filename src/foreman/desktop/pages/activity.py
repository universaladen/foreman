"""Live activity: what is running, what it is doing, and what went wrong."""

from PySide6.QtWidgets import QCheckBox, QComboBox, QHBoxLayout, QTextEdit, QVBoxLayout

from foreman.desktop.context import Context, NeedsFirstError
from foreman.desktop.format import BAD, WARN, duration, event_line
from foreman.desktop.pages.base import Page
from foreman.desktop.widgets import append_line, fill, log_view, muted, section, selected_key, table
from foreman.domain.events import Event
from foreman.security.display import clean

EVERYTHING, SELECTED, PROBLEMS = "Everything", "Selected task", "Problems only"
_LINES = 1000
_BATCH = 200


class ActivityPage(Page):
    key = "activity"
    advanced = True
    title = "Live activity"
    summary = "What is running now, what each agent is doing, and what went wrong."

    def __init__(self, ctx: Context) -> None:
        super().__init__(ctx)
        self._last = 0
        self._shown = ""
        self._titles: dict[str, str] = {}

        self.mode = QComboBox()
        self.mode.addItems([EVERYTHING, SELECTED, PROBLEMS])
        ctx.controls.register("activity.filter", self.mode)
        self.mode.currentIndexChanged.connect(ctx.guard(self._restart))
        self.follow = QCheckBox("Follow new activity")
        self.follow.setChecked(True)
        ctx.controls.register("activity.follow", self.follow)
        self.follow.toggled.connect(ctx.guard(self._scroll))
        self.toolbar.addWidget(self.mode)
        self.toolbar.addWidget(self.follow)
        self.toolbar.addWidget(
            ctx.button("activity.stop", "Stop selected task", self._stop_selected)
        )

        columns = QHBoxLayout()
        columns.setSpacing(18)
        left, right = QVBoxLayout(), QVBoxLayout()
        left.addWidget(section("Running now"))
        self.running = table(["Task", "Agent", "Engine", "For"], stretch=0)
        self.running.itemSelectionChanged.connect(ctx.guard(self._picked))
        left.addWidget(self.running, 1)
        left.addWidget(section("Latest check output for the selected task"))
        self.output = QTextEdit()
        self.output.setReadOnly(True)
        left.addWidget(self.output, 1)
        right.addWidget(section("Activity"))
        self.log = log_view()
        self.log.document().setMaximumBlockCount(_LINES)
        right.addWidget(self.log, 1)
        right.addWidget(
            muted(
                "Engines work on files and cannot run commands, so there is no terminal. "
                "Foreman runs each task's checks itself; their output appears on the left."
            )
        )
        columns.addLayout(left, 2)
        columns.addLayout(right, 3)
        self.body.addLayout(columns, 1)

    # What is shown

    def refresh(self) -> None:
        running = self.app.dashboard.running()
        fill(
            self.running,
            [
                (
                    i.task.id,
                    [i.task.title, i.task.agent, i.engine or "by hand", duration(i.elapsed)],
                )
                for i in running
            ],
        )
        self._append_new()
        self._show_output()

    def _wanted(self, record: Event) -> bool:
        mode = self.mode.currentText()
        if mode == SELECTED:
            return record.task_id is not None and record.task_id == selected_key(self.running)
        if mode == PROBLEMS:
            return event_line(record)[0] in (BAD, WARN)
        return True

    def _subject(self, record: Event) -> str:
        task_id = record.task_id
        if task_id is None:
            return ""
        if task_id not in self._titles:
            self._titles = {t.id: t.title for b in self.app.boards() for t in b.tasks}
        return self._titles.get(task_id, "")[:30]

    def _append_new(self) -> None:
        while True:
            batch = self.app.events(after=self._last, limit=_BATCH)
            for number, record in batch:
                self._last = number
                if self._wanted(record):
                    tone, text = event_line(record, self._subject(record))
                    append_line(self.log, text, tone)
            if len(batch) < _BATCH:
                break
        self._scroll()

    def _restart(self) -> None:
        """Show the log again from the start, because the filter or the task changed."""
        self.log.clear()
        self._last = 0
        self._append_new()

    def _scroll(self) -> None:
        if self.follow.isChecked():
            bar = self.log.verticalScrollBar()
            bar.setValue(bar.maximum())

    def _picked(self) -> None:
        self._show_output()
        if self.mode.currentText() == SELECTED:
            self._restart()

    def _show_output(self) -> None:
        task_id = selected_key(self.running)
        if task_id is None:
            if self._shown:
                self.output.clear()
                self._shown = ""
            return
        evidence = self.app.task_detail(task_id).evidence
        results = [c for c in (evidence.checks if evidence else ()) if c.output_excerpt.strip()]
        text = clean(results[-1].output_excerpt) if results else "No check has produced output yet."
        if text != self._shown:
            self._shown = text
            self.output.setPlainText(text)

    # What you can do

    def _stop_selected(self) -> None:
        task_id = selected_key(self.running)
        if task_id is None:
            raise NeedsFirstError("Select a running task first.")
        task = self.app.cancel_task(task_id)
        self.ctx.say(f"Asked '{task.title}' to stop")
        self.refresh()
