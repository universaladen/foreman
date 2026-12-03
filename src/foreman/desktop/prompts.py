"""Asking the person things. Replaced in tests by a version that answers by itself."""

from pathlib import Path

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QFileDialog, QMessageBox, QWidget

from foreman.desktop.forms import FormDialog


class Prompts:
    def __init__(self, parent: QWidget | None = None) -> None:
        self.parent = parent

    def form(self, dialog: FormDialog) -> str | None:
        """Show the dialog. The key of the button pressed, or None if it was dismissed."""
        dialog.setParent(self.parent, dialog.windowFlags())
        dialog.exec()
        return dialog.result_key

    def confirm(self, title: str, text: str) -> bool:
        box = QMessageBox(self.parent)
        box.setWindowTitle(title)
        box.setText(text)
        box.setIcon(QMessageBox.Icon.Question)
        box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        box.setDefaultButton(QMessageBox.StandardButton.No)
        return box.exec() == QMessageBox.StandardButton.Yes

    def error(self, title: str, text: str) -> None:
        QMessageBox.warning(self.parent, title, text)

    def info(self, title: str, text: str) -> None:
        QMessageBox.information(self.parent, title, text)

    def reveal(self, path: Path) -> None:
        """Open a folder in the file manager."""
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def folder(self, title: str) -> Path | None:
        chosen = QFileDialog.getExistingDirectory(self.parent, title)
        return Path(chosen) if chosen else None

    def open_file(self, title: str, pattern: str) -> Path | None:
        chosen, _ = QFileDialog.getOpenFileName(self.parent, title, "", pattern)
        return Path(chosen) if chosen else None

    def save_file(self, title: str, name: str, pattern: str) -> Path | None:
        chosen, _ = QFileDialog.getSaveFileName(self.parent, title, name, pattern)
        return Path(chosen) if chosen else None
