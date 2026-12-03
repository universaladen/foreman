"""Small building blocks shared by the pages."""

from collections.abc import Sequence

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QTextCharFormat
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QHeaderView,
    QLabel,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from foreman.desktop.format import COLORS, MUTED

KEY = Qt.ItemDataRole.UserRole


def heading(text: str) -> QLabel:
    label = QLabel(text)
    label.setProperty("role", "title")
    return label


def section(text: str) -> QLabel:
    label = QLabel(text)
    label.setProperty("role", "section")
    return label


def muted(text: str = "") -> QLabel:
    label = QLabel(text)
    label.setProperty("role", "muted")
    label.setWordWrap(True)
    return label


def card() -> tuple[QFrame, QVBoxLayout]:
    frame = QFrame()
    frame.setProperty("role", "card")
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(16, 14, 16, 14)
    layout.setSpacing(6)
    return frame, layout


def pill(text: str, tone: str = MUTED) -> QLabel:
    label = QLabel(text)
    label.setStyleSheet(
        f"background: {COLORS[tone]}; color: white; border-radius: 9px; padding: 2px 10px;"
    )
    label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    return label


def table(headers: Sequence[str], *, stretch: int | Sequence[int] = 0) -> QTableWidget:
    """A read-only table whose rows can be selected, one at a time."""
    view = QTableWidget(0, len(headers))
    view.setHorizontalHeaderLabels(list(headers))
    view.verticalHeader().setVisible(False)
    view.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    view.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    view.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    view.setAlternatingRowColors(True)
    view.setShowGrid(False)
    view.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
    for column in (stretch,) if isinstance(stretch, int) else stretch:
        view.horizontalHeader().setSectionResizeMode(column, QHeaderView.ResizeMode.Stretch)
    view.horizontalHeader().setHighlightSections(False)
    view.horizontalHeader().setDefaultAlignment(
        Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
    )
    view.setTextElideMode(Qt.TextElideMode.ElideMiddle)
    return view


def selected_key(view: QTableWidget) -> str | None:
    rows = view.selectionModel().selectedRows()
    if not rows:
        return None
    item = view.item(rows[0].row(), 0)
    return None if item is None else item.data(KEY)


def fill(
    view: QTableWidget, rows: Sequence[tuple[str, Sequence[str]]], *, first: bool = False
) -> None:
    """Replace the rows, keeping the same row selected if it is still there.

    With ``first``, the first row is selected when nothing else is.
    """
    keep = selected_key(view)
    view.setUpdatesEnabled(False)
    view.setRowCount(len(rows))
    for number, (key, cells) in enumerate(rows):
        for column, text in enumerate(cells):
            item = QTableWidgetItem(text)
            item.setToolTip(text)
            if column == 0:
                item.setData(KEY, key)
            view.setItem(number, column, item)
    kept = keep is not None and select(view, keep)
    if first and rows and not kept:
        view.selectRow(0)
    view.setUpdatesEnabled(True)


def select(view: QTableWidget, key: str) -> bool:
    for row in range(view.rowCount()):
        item = view.item(row, 0)
        if item is not None and item.data(KEY) == key:
            view.selectRow(row)
            return True
    return False


def log_view() -> QTextEdit:
    view = QTextEdit()
    view.setReadOnly(True)
    view.setLineWrapMode(QTextEdit.LineWrapMode.WidgetWidth)
    return view


def append_line(view: QTextEdit, text: str, tone: str = MUTED) -> None:
    cursor = view.textCursor()
    cursor.movePosition(cursor.MoveOperation.End)
    style = QTextCharFormat()
    style.setForeground(QColor(COLORS[tone]))
    cursor.insertText(text + "\n", style)


def wrap(widget: QWidget, *, margins: int = 24) -> QWidget:
    """Give a page's content breathing room."""
    outer = QWidget()
    layout = QVBoxLayout(outer)
    layout.setContentsMargins(margins, margins, margins, margins)
    layout.setSpacing(14)
    layout.addWidget(widget)
    return outer
