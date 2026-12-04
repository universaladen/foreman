"""What every page has in common."""

from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget

from foreman.desktop.context import Context
from foreman.desktop.widgets import heading, muted


class Page(QWidget):
    key = ""
    title = ""
    summary = ""
    headline = ""
    """The heading shown on the page, when it differs from the name in the navigation."""
    advanced = False
    """Kept out of the navigation until the person asks for the advanced screens."""

    def __init__(self, ctx: Context) -> None:
        super().__init__()
        self.ctx = ctx
        self.app = ctx.app
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(28, 24, 28, 20)
        self.body.setSpacing(14)
        self.toolbar = QHBoxLayout()
        self.toolbar.setSpacing(8)
        top = QHBoxLayout()
        titles = QVBoxLayout()
        titles.setSpacing(2)
        titles.addWidget(heading(self.headline or self.title))
        if self.summary:
            titles.addWidget(muted(self.summary))
        top.addLayout(titles, 1)
        top.addLayout(self.toolbar)
        self.body.addLayout(top)

    @property
    def live(self) -> bool:
        """Whether the page should be redrawn even when nothing new has been recorded."""
        return False

    def refresh(self) -> None:
        """Show what the service holds now. Called when the page is shown or things change."""

    def open(self, target: str | None) -> None:
        """Go to one thing on this page, for example a task."""
