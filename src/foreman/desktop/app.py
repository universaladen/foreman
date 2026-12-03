"""Starting the desktop app."""

import sys

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from foreman.config.paths import AppPaths
from foreman.desktop import theme
from foreman.desktop.context import Context
from foreman.desktop.engine import Engine
from foreman.desktop.prompts import Prompts
from foreman.desktop.window import MainWindow
from foreman.domain.errors import ForemanError
from foreman.service.app import Foreman

CHECK_START = "--check-start"
_CHECK_MS = 1500


def main() -> int:
    application = QApplication.instance() or QApplication(sys.argv)
    assert isinstance(application, QApplication)  # noqa: S101 - created just above
    application.setApplicationName("Foreman")
    theme.apply(application)
    try:
        with Foreman.open(AppPaths.resolve()) as app:
            engine = Engine()
            try:
                prompts = Prompts()
                ctx = Context(app, engine, prompts)
                window = MainWindow(ctx)
                prompts.parent = window
                window.show()
                if CHECK_START in sys.argv:
                    # Prove the program can start, then leave: used to test an installation.
                    QTimer.singleShot(_CHECK_MS, application.quit)
                return application.exec()
            finally:
                engine.stop()
    except ForemanError as error:
        Prompts().error("Foreman cannot start", str(error))
        return 1
