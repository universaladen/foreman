"""The main window: navigation on the left, one screen on the right."""

from PySide6.QtCore import QTimer
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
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
        side = QVBoxLayout()
        side.setContentsMargins(0, 0, 0, 0)
        brand = QLabel("Foreman")
        brand.setObjectName("brand")
        side.addWidget(brand)
        self.nav = QListWidget()
        self.nav.setObjectName("nav")
        self.nav.setFixedWidth(220)
        side.addWidget(self.nav, 1)
        row.addLayout(side)
        self.stack = QStackedWidget()
        row.addWidget(self.stack, 1)
        self.setCentralWidget(root)

        for page in self._order:
            self.pages[page.key] = page
            self.nav.addItem(page.title)
            self.stack.addWidget(page)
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

    def _shown(self, row: int) -> None:
        if row >= 0:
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
        if newest != self._seen:
            self._seen = newest
            self.current.refresh()

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 - Qt's name
        self.timer.stop()
        self.ctx.engine.stop()
        super().closeEvent(event)
