"""Settings: limits, memory, engines, logging. Saved to config.toml and used at once."""

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLineEdit,
    QPlainTextEdit,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from foreman.config.settings import LogLevel, Settings
from foreman.desktop.context import Context
from foreman.desktop.pages.base import Page
from foreman.desktop.widgets import card, muted, section


def _spin(low: int, high: int) -> QSpinBox:
    box = QSpinBox()
    box.setRange(low, high)
    return box


class SettingsPage(Page):
    key = "settings"
    advanced = True
    title = "Settings"
    summary = "Limits, memory, engines and logging. Saved changes apply to the next attempt."

    def __init__(self, ctx: Context) -> None:
        super().__init__(ctx)
        for button in (
            ctx.button("settings.revert", "Revert", self.refresh),
            ctx.button("settings.save", "Save", self._save, primary=True),
        ):
            self.toolbar.addWidget(button)

        self.parallel = _spin(1, 16)
        self.claude_sessions = _spin(1, 8)
        self.attempts = _spin(1, 10)
        self.timeout = _spin(1, 24 * 60)
        self.memory_on = QCheckBox("Remember accepted work and recall it for new tasks")
        self.budget = _spin(500, 40_000)
        self.entries = _spin(1, 30)
        self.routing = QPlainTextEdit()
        self.routing.setMaximumHeight(90)
        self.claude_model = QLineEdit()
        self.claude_model.setPlaceholderText("let Claude Code choose")
        self.claude_turns = _spin(1, 500)
        self.model_turns = _spin(1, 500)
        self.level = QComboBox()
        self.level.addItems([level.value for level in LogLevel])

        columns = QHBoxLayout()
        columns.setSpacing(18)
        left, right = QVBoxLayout(), QVBoxLayout()
        left.addWidget(section("Limits"))
        left.addWidget(
            self._form(
                ("Tasks at once", self.parallel),
                ("Claude Code sessions at once", self.claude_sessions),
                ("Attempts per task", self.attempts),
                ("Minutes per attempt", self.timeout),
            )
        )
        left.addWidget(section("Memory"))
        left.addWidget(
            self._form(
                ("", self.memory_on),
                ("Most characters of notes per task", self.budget),
                ("Most notes per task", self.entries),
            )
        )
        left.addStretch(1)
        right.addWidget(section("Engines"))
        right.addWidget(
            self._form(
                ("Default engines, best first, one per line", self.routing),
                ("Claude Code model", self.claude_model),
                ("Claude Code steps per attempt", self.claude_turns),
                ("Other models' steps per attempt", self.model_turns),
            )
        )
        right.addWidget(section("Logging"))
        right.addWidget(self._form(("Level (used the next time Foreman starts)", self.level)))
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(ctx.button("settings.verify_log", "Check the activity log", self._verify))
        row.addWidget(ctx.button("settings.open_data", "Open data folder", self._open_data))
        row.addWidget(ctx.button("settings.open_logs", "Open log folder", self._open_logs))
        right.addLayout(row)
        right.addStretch(1)
        columns.addLayout(left, 1)
        columns.addLayout(right, 1)
        self.body.addLayout(columns, 1)
        self.body.addWidget(
            muted(
                "You review every task: nothing is accepted automatically, and the autonomous "
                "level is not available. Commands are approved per project on the Projects "
                "page. Providers and keys are on the Models page."
            )
        )

    @staticmethod
    def _form(*rows: tuple[str, QWidget]) -> QFrame:
        frame, inside = card()
        form = QFormLayout()
        form.setSpacing(10)
        for label, widget in rows:
            form.addRow(label, widget)
        inside.addLayout(form)
        return frame

    def refresh(self) -> None:
        settings = self.app.config.current()
        self.parallel.setValue(settings.limits.max_parallel_runs)
        self.claude_sessions.setValue(settings.limits.max_claude_sessions)
        self.attempts.setValue(settings.limits.task_max_attempts)
        self.timeout.setValue(settings.limits.run_timeout_minutes)
        self.memory_on.setChecked(settings.memory.enabled)
        self.budget.setValue(settings.memory.budget_chars)
        self.entries.setValue(settings.memory.max_entries)
        self.routing.setPlainText("\n".join(settings.routing.default))
        self.claude_model.setText(settings.claude.model or "")
        self.claude_turns.setValue(settings.claude.max_turns)
        self.model_turns.setValue(settings.model_agent.max_turns)
        self.level.setCurrentText(settings.logging.level.value)

    def _save(self) -> None:
        engines = tuple(
            line.strip() for line in self.routing.toPlainText().splitlines() if line.strip()
        )

        def change(settings: Settings) -> Settings:
            return settings.evolve(
                limits=settings.limits.evolve(
                    max_parallel_runs=self.parallel.value(),
                    max_claude_sessions=self.claude_sessions.value(),
                    task_max_attempts=self.attempts.value(),
                    run_timeout_minutes=self.timeout.value(),
                ),
                memory=settings.memory.evolve(
                    enabled=self.memory_on.isChecked(),
                    budget_chars=self.budget.value(),
                    max_entries=self.entries.value(),
                ),
                routing=settings.routing.evolve(default=engines),
                claude=settings.claude.evolve(
                    model=self.claude_model.text().strip() or None,
                    max_turns=self.claude_turns.value(),
                ),
                model_agent=settings.model_agent.evolve(max_turns=self.model_turns.value()),
                logging=settings.logging.evolve(level=LogLevel(self.level.currentText())),
            )

        self.app.config.update(change)
        self.ctx.say(f"Saved to {self.app.config.path}")
        self.refresh()

    def _verify(self) -> None:
        check = self.app.verify_log()
        if check.broken_at is not None:
            self.ctx.prompts.error(
                "Activity log",
                f"The log was altered: it no longer matches at event {check.broken_at}.",
            )
            return
        older = f" {check.older} older events predate the check." if check.older else ""
        self.ctx.prompts.info("Activity log", f"Intact: {check.checked} events checked.{older}")

    def _open_data(self) -> None:
        self.ctx.prompts.reveal(self.app.paths.root)

    def _open_logs(self) -> None:
        self.ctx.prompts.reveal(self.app.paths.logs)
