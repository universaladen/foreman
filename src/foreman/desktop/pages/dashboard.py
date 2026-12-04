"""Dashboard: what is going on, and what needs you."""

from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QLabel, QProgressBar, QVBoxLayout

from foreman.desktop import runs
from foreman.desktop.context import Context
from foreman.desktop.format import duration, event_line
from foreman.desktop.pages.base import Page
from foreman.desktop.widgets import (
    append_line,
    card,
    fill,
    log_view,
    muted,
    section,
    selected_key,
    table,
)
from foreman.domain.backend import HealthState, HealthStatus
from foreman.security.display import clean

_HEALTH = {
    HealthState.HEALTHY: "ready",
    HealthState.UNAUTHENTICATED: "needs sign-in or a key",
    HealthState.UNREACHABLE: "not reachable",
    HealthState.RATE_LIMITED: "at its usage limit",
    HealthState.NOT_INSTALLED: "not installed",
}


class DashboardPage(Page):
    key = "dashboard"
    advanced = True
    title = "Dashboard"
    summary = "Everything in progress, and what is waiting for you."

    def __init__(self, ctx: Context) -> None:
        super().__init__(ctx)
        self.health: list[HealthStatus] = []
        run = ctx.button(
            "dashboard.run",
            "Run ready tasks",
            lambda: runs.run_tasks(ctx),
            primary=True,
            tip="Let the engines work on every task that is ready.",
        )
        self.stop = ctx.button(
            "dashboard.stop", "Stop", lambda: runs.stop_run(ctx), tip="Stop the run in progress."
        )
        check = ctx.button(
            "dashboard.check_engines",
            "Check engines",
            self._check_engines,
            tip="Is each engine ready? Nothing is sent to a model.",
        )
        for button in (check, self.stop, run):
            self.toolbar.addWidget(button)

        figures = QGridLayout()
        figures.setSpacing(12)
        self.figure: dict[str, QLabel] = {}
        for column, (name, caption) in enumerate(
            (
                ("projects", "Projects"),
                ("objectives", "Objectives"),
                ("tasks", "Tasks done"),
                ("notes", "Notes remembered"),
            )
        ):
            frame, inside = card()
            value = QLabel("0")
            value.setProperty("role", "figure")
            inside.addWidget(value)
            inside.addWidget(muted(caption))
            if name == "tasks":
                self.progress = QProgressBar()
                self.progress.setTextVisible(False)
                inside.addWidget(self.progress)
            self.figure[name] = value
            figures.addWidget(frame, 0, column)
        self.body.addLayout(figures)

        columns = QHBoxLayout()
        columns.setSpacing(18)
        left, right = QVBoxLayout(), QVBoxLayout()
        left.addWidget(section("Running now"))
        self.running = table(["Task", "Project", "Agent", "Engine", "Attempt", "For"], stretch=0)
        left.addWidget(self.running, 1)
        left.addWidget(section("Waiting for you"))
        self.waiting = table(["Task", "Project", "What is needed"], stretch=0)
        left.addWidget(self.waiting, 1)
        open_task = ctx.button(
            "dashboard.open",
            "Open in Workflow",
            self._open_waiting,
            tip="Go to the selected task.",
        )
        left.addWidget(open_task)
        right.addWidget(section("Recent activity"))
        self.recent = log_view()
        right.addWidget(self.recent, 2)
        right.addWidget(section("System"))
        frame, inside = card()
        self.system = QLabel()
        self.system.setWordWrap(True)
        self.system.setTextInteractionFlags(
            self.system.textInteractionFlags().TextSelectableByMouse
        )
        inside.addWidget(self.system)
        right.addWidget(frame)
        columns.addLayout(left, 3)
        columns.addLayout(right, 2)
        self.body.addLayout(columns, 1)

    def refresh(self) -> None:
        view = self.app.dashboard.overview()
        self.figure["projects"].setText(str(view.projects))
        self.figure["objectives"].setText(str(view.objectives))
        self.figure["tasks"].setText(f"{view.done} of {view.tasks}")
        self.figure["notes"].setText(str(view.memory_notes))
        self.progress.setRange(0, max(view.tasks, 1))
        self.progress.setValue(view.done)
        fill(
            self.running,
            [
                (
                    item.task.id,
                    [
                        item.task.title,
                        item.project,
                        item.task.agent,
                        item.engine or "by hand",
                        str(item.attempt),
                        duration(item.elapsed),
                    ],
                )
                for item in view.running
            ],
        )
        fill(
            self.waiting,
            [(w.task.id, [w.task.title, w.project, w.why]) for w in view.waiting],
        )
        self.recent.clear()
        for _, record in view.recent:
            subject = view.titles.get(record.task_id or "", "")
            tone, text = event_line(record, subject[:30])
            append_line(self.recent, text, tone)
        self.stop.setEnabled(self.ctx.engine.busy(runs.RUN_LABEL))
        self._show_system(view.version, view.problems)

    def _show_system(self, version: str, problems: tuple[str, ...]) -> None:
        lines = [f"Foreman {version}", f"Data folder: {self.app.paths.root}"]
        if self.health:
            lines += [
                f"{status.backend_id}: {_HEALTH[status.state]}"
                + (
                    f" ({status.detail})"
                    if status.detail and status.state is not HealthState.HEALTHY
                    else ""
                )
                for status in self.health
            ]
        else:
            lines.append("Engines: press 'Check engines' to see which are ready.")
        lines += [f"Problem: {problem}" for problem in problems]
        self.system.setText(clean("\n".join(lines)))

    def _check_engines(self) -> None:
        def show(found: list[HealthStatus]) -> None:
            self.health = found
            self.refresh()

        self.ctx.run_async("Check engines", self.app.check_all_backends, show)

    def _open_waiting(self) -> None:
        task_id = selected_key(self.waiting) or selected_key(self.running)
        if task_id is None:
            self.ctx.prompts.info("Dashboard", "Select a task first.")
            return
        self.ctx.navigate("workflow", task_id)
