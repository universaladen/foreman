"""The main window: navigation on the left, one screen on the right.

Home and History are always listed. The other screens appear under "Advanced".
"""

from PySide6.QtCore import QTimer
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QMainWindow,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from foreman.desktop.context import Context
from foreman.desktop.pages import build_pages
from foreman.desktop.pages.base import Page
from foreman.desktop.widgets import muted

REFRESH_MS = 1000


class MainWindow(QMainWindow):
    def __init__(self, ctx: Context, *, poll: bool = True) -> None:
        super().__init__()
        self.ctx = ctx
        self.setWindowTitle("Foreman")
        self.setMinimumSize(1000, 640)  # smaller than this and the layouts no longer fit
        self.resize(1280, 820)
        self.pages: dict[str, Page] = {}
        self._order: list[Page] = build_pages(ctx)

        root = QWidget()
        row = QHBoxLayout(root)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        panel = QFrame()
        panel.setObjectName("side")
        panel.setFixedWidth(220)
        side = QVBoxLayout(panel)
        side.setContentsMargins(0, 0, 0, 0)
        brand = QLabel("Foreman")
        brand.setObjectName("brand")
        side.addWidget(brand)
        self.nav = QListWidget()
        self.nav.setObjectName("nav")
        side.addWidget(self.nav, 1)
        foot = QVBoxLayout()
        foot.setContentsMargins(12, 8, 12, 10)
        self.advanced = ctx.button(
            "window.advanced",
            "Show advanced",
            lambda: self._show_advanced(self.advanced.isChecked()),
            tip="Projects, engines, the task board, the log and settings",
        )
        self.advanced.setCheckable(True)
        foot.addWidget(self.advanced)
        self.model = muted()
        self.model.setFixedWidth(196)
        foot.addWidget(self.model)
        side.addLayout(foot)
        row.addWidget(panel)
        self.stack = QStackedWidget()
        row.addWidget(self.stack, 1)
        self.setCentralWidget(root)

        for page in self._order:
            self.pages[page.key] = page
            self.nav.addItem(page.title)
            self.stack.addWidget(page)
        self._show_advanced(False)
        self.nav.currentRowChanged.connect(self._shown)

        self.message = QLabel("")
        self.busy = QLabel("")
        self.statusBar().addWidget(self.message, 1)
        self.statusBar().addPermanentWidget(self.busy)
        ctx.navigate = self.show_page
        ctx.say = self.message.setText
        ctx.engine.changed.connect(self._jobs_changed)

        self._seen = -1
        self.timer = QTimer(self)
        self.timer.setInterval(REFRESH_MS)
        self.timer.timeout.connect(self.poll)
        if poll:
            self.timer.start()
        self.nav.setCurrentRow(0)

    @property
    def current(self) -> Page:
        page = self.stack.currentWidget()
        assert isinstance(page, Page)  # noqa: S101 - only pages are added
        return page

    def _show_advanced(self, shown: bool) -> None:
        self.advanced.setChecked(shown)
        self.advanced.setText("Hide advanced" if shown else "Show advanced")
        for row, page in enumerate(self._order):
            if page.advanced:
                self.nav.item(row).setHidden(not shown)
        row = self.nav.currentRow()
        if not shown and row >= 0 and self._order[row].advanced:
            self.nav.setCurrentRow(0)

    def _show_model(self) -> None:
        backend, _, model = self.ctx.app.settings.routing.default[0].partition(":")
        self.model.setText(f"Model: {model} ({backend})" if model else f"Engine: {backend}")

    def _shown(self, row: int) -> None:
        if row >= 0:
            if self._order[row].advanced and not self.advanced.isChecked():
                self._show_advanced(True)
            self._show_model()
            self.stack.setCurrentIndex(row)
            self.current.refresh()

    def show_page(self, key: str, target: str | None = None) -> None:
        page = self.pages[key]
        row = self._order.index(page)
        if self.nav.currentRow() == row:
            page.refresh()  # no change of row means no signal, so show fresh data ourselves
        else:
            self.nav.setCurrentRow(row)
        page.open(target)

    def _jobs_changed(self) -> None:
        names = sorted({job.label for job in self.ctx.engine.jobs.values()})
        self.busy.setText("Working: " + ", ".join(names) if names else "")
        self.current.refresh()

    def poll(self) -> None:
        """Refresh the visible screen if anything changed, including from another process."""
        newest = self.ctx.app.dashboard.latest_event()
        if newest != self._seen or self.current.live:
            self._seen = newest
            self.current.refresh()

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 - Qt's name
        self.timer.stop()
        self.ctx.engine.stop()
        super().closeEvent(event)
