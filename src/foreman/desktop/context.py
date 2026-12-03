"""What every page is given, and how an action is run safely.

An action runs, and if the service refuses it the person is told why in plain words.
Nothing here decides anything; that is the service layer's job.
"""

import asyncio
import logging
from collections.abc import Callable, Coroutine
from typing import Any

from PySide6.QtWidgets import QPushButton, QWidget

from foreman.desktop.engine import Engine, Job
from foreman.desktop.prompts import Prompts
from foreman.domain.errors import ForemanError
from foreman.security.display import clean
from foreman.service.app import Foreman

log = logging.getLogger(__name__)


class NeedsFirstError(ForemanError):
    """Something the person must do first, such as choosing a row. Shown as plain guidance."""


def _nowhere(page: str, target: str | None = None) -> None:
    """Until a window exists there is nowhere to go."""


def _silence(text: str) -> None:
    """Until a window exists there is nowhere to say it."""


class Controls:
    """Every control a person can use, by name. Tests use it to be sure none is left untested."""

    def __init__(self) -> None:
        self._found: dict[str, QWidget] = {}

    def register(self, name: str, widget: QWidget) -> None:
        if name in self._found:
            raise ValueError(f"two controls are named {name}")
        widget.setObjectName(name)
        self._found[name] = widget

    def __getitem__(self, name: str) -> QWidget:
        return self._found[name]

    def names(self) -> set[str]:
        return set(self._found)


class Context:
    def __init__(self, app: Foreman, engine: Engine, prompts: Prompts) -> None:
        self.app = app
        self.engine = engine
        self.prompts = prompts
        self.controls = Controls()
        self.navigate: Callable[[str, str | None], None] = _nowhere
        """Go to a page, optionally to one thing on it. Set by the window."""
        self.say: Callable[[str], None] = _silence
        """Show a short message in the status bar. Set by the window."""

    def fail(self, title: str, error: BaseException) -> None:
        if isinstance(error, ForemanError):
            self.prompts.error(title, clean(str(error)))
        else:
            log.error("%s failed", title, exc_info=error)
            self.prompts.error(title, "Something went wrong. Details are in the log file.")

    def guard(self, handler: Callable[[], object], title: str = "Foreman") -> Callable[..., None]:
        """Wrap an action so that a refusal becomes a message, never a crash."""

        def run(*_args: object) -> None:
            try:
                handler()
            except Exception as error:
                self.fail(title, error)

        return run

    def button(
        self,
        name: str,
        text: str,
        handler: Callable[[], object],
        *,
        primary: bool = False,
        tip: str = "",
    ) -> QPushButton:
        button = QPushButton(text)
        if primary:
            button.setProperty("primary", True)
        if tip:
            button.setToolTip(tip)
        button.clicked.connect(self.guard(handler, text.rstrip(".")))
        self.controls.register(name, button)
        return button

    def run_async(
        self,
        label: str,
        factory: Callable[[], Coroutine[Any, Any, Any]],
        on_result: Callable[[Any], object] = lambda _result: None,
    ) -> Job:
        """Do slow work in the background. ``on_result`` runs here when it finishes."""

        def done(result: Any) -> None:
            self.say(f"{label}: finished")
            try:
                on_result(result)
            except Exception as error:
                self.fail(label, error)

        def failed(error: BaseException) -> None:
            if isinstance(error, asyncio.CancelledError):
                self.say(f"{label}: stopped")
            else:
                self.say(f"{label}: failed")
                self.fail(label, error)

        self.say(f"{label}...")
        return self.engine.run(label, factory, done, failed)
