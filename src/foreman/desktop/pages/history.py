"""History: every change you have asked for, and where it got to."""

from foreman.desktop import adding, viewers
from foreman.desktop.context import Context, NeedsFirstError
from foreman.desktop.pages.base import Page
from foreman.desktop.progress import NOT_ADDED, progress
from foreman.desktop.widgets import fill, muted, selected_key, table
from foreman.service.dashboard import is_draft


class HistoryPage(Page):
    key = "history"
    title = "History"
    summary = "Every change you have asked for, newest first."

    def __init__(self, ctx: Context) -> None:
        super().__init__(ctx)
        self._waiting: set[str] = set()
        self.open_button = ctx.button("history.open", "Open on Home", self._open)
        self.report_button = ctx.button("history.report", "Report...", self._report)
        self.add_button = ctx.button(
            "history.add_work", "Add to my project", self._add, primary=True
        )
        for button in (self.open_button, self.report_button, self.add_button):
            self.toolbar.addWidget(button)
        self.empty = muted("Nothing yet. Ask for a change on Home.")
        self.body.addWidget(self.empty)
        self.table = table(["Change", "Project", "Where it stands"], stretch=0)
        ctx.controls.register("history.list", self.table)
        self.table.itemSelectionChanged.connect(ctx.guard(self._picked))
        self.table.itemDoubleClicked.connect(ctx.guard(self._open, "Open"))
        self.body.addWidget(self.table, 1)

    def refresh(self) -> None:
        rows = []
        self._waiting = set()
        for board in reversed(self.app.boards()):
            if is_draft(board.objective):
                continue
            words = progress(self.app, board).words
            if words == NOT_ADDED:
                self._waiting.add(board.objective.id)
            rows.append((board.objective.id, [board.objective.text, board.project.name, words]))
        fill(self.table, rows, first=True)
        self.empty.setVisible(not rows)
        self._picked()

    def _picked(self) -> None:
        key = selected_key(self.table)
        self.open_button.setEnabled(key is not None)
        self.report_button.setEnabled(key is not None)
        self.add_button.setEnabled(key in self._waiting)

    def _need(self) -> str:
        key = selected_key(self.table)
        if key is None:
            raise NeedsFirstError("Select a change first.")
        return key

    def _open(self) -> None:
        self.ctx.navigate("home", self._need())

    def _report(self) -> None:
        viewers.show_report(self.ctx, self._need())

    def _add(self) -> None:
        try:
            adding.add(self.ctx, self._need())
        finally:
            self.refresh()
