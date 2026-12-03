"""Driving the desktop app the way a person does. Test doubles live here and nowhere in the app."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")  # before Qt is loaded

import time
from collections import deque
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtWidgets import QApplication, QWidget

from foreman.config.paths import AppPaths
from foreman.core.executor import Assignment
from foreman.desktop.context import Context
from foreman.desktop.engine import Engine
from foreman.desktop.forms import FormDialog
from foreman.desktop.prompts import Prompts
from foreman.desktop.window import MainWindow
from foreman.service.app import Foreman
from support import ScriptedExecutor, set_value
from web_stub import MemoryVault

COVERED: set[str] = set()
"""Every control some test has used. The last test checks that this is all of them."""

FormScript = Callable[[FormDialog], None]

PLAN_REPLY = """\
Here is a plan.

```toml
objective = "Raise the value"

[[task]]
key = "raise"
title = "Raise the value"
description = "Set VALUE to 2 in app.py"
agent = "coding"
writes = true
scope = ["app.py"]

[[task.check]]
description = "value is 2"
run = ["python", "-c", "import app; assert app.VALUE == 2"]
```
"""


class ScriptedPrompts(Prompts):
    """Answers every question from a script, and fails on a question nobody expected."""

    def __init__(self) -> None:
        super().__init__(None)
        self.forms: deque[FormScript] = deque()
        self.confirms: deque[bool] = deque()
        self.folders: deque[Path | None] = deque()
        self.open_files: deque[Path | None] = deque()
        self.save_files: deque[Path | None] = deque()
        self.errors: list[tuple[str, str]] = []
        self.infos: list[tuple[str, str]] = []
        self.asked: list[str] = []
        self.shown: list[FormDialog] = []
        self.revealed: list[Path] = []

    def form(self, dialog: FormDialog) -> str | None:
        assert self.forms, f"an unexpected dialog: {dialog.windowTitle()}"
        self.forms.popleft()(dialog)
        self.shown.append(dialog)
        return dialog.result_key

    def confirm(self, title: str, text: str) -> bool:
        assert self.confirms, f"an unexpected question: {title}: {text}"
        self.asked.append(text)
        return self.confirms.popleft()

    def error(self, title: str, text: str) -> None:
        self.errors.append((title, text))

    def info(self, title: str, text: str) -> None:
        self.infos.append((title, text))

    def reveal(self, path: Path) -> None:
        self.revealed.append(path)

    def folder(self, title: str) -> Path | None:
        assert self.folders, f"an unexpected folder dialog: {title}"
        return self.folders.popleft()

    def open_file(self, title: str, pattern: str) -> Path | None:
        assert self.open_files, f"an unexpected open dialog: {title}"
        return self.open_files.popleft()

    def save_file(self, title: str, name: str, pattern: str) -> Path | None:
        assert self.save_files, f"an unexpected save dialog: {title}"
        return self.save_files.popleft()


def press(key: str, /, **values: Any) -> FormScript:
    """A script that fills in some fields and presses a button."""

    def run(dialog: FormDialog) -> None:
        for name, value in values.items():
            dialog.set(name, value)
        dialog.press(key)

    return run


def dismiss(dialog: FormDialog) -> None:
    """A script that closes the dialog without pressing anything."""


class DesktopExecutor(ScriptedExecutor):
    """Stands in for every engine: it plans for the project-manager agent, and edits for others."""

    def __init__(self, delay: float = 0) -> None:
        super().__init__(self._edit, delay=delay)
        self.summary_for = self._reply

    def accepts(self, task: object) -> bool:
        return True

    @staticmethod
    def _edit(assignment: Assignment) -> None:
        if assignment.task.writes_files:
            set_value(assignment.workspace, 2)

    @staticmethod
    def _reply(assignment: Assignment) -> str:
        return PLAN_REPLY if assignment.task.agent == "project-manager" else "Changed app.py"


def wait_for(qapp: QApplication, done: Callable[[], bool], timeout: float = 300) -> None:
    """Let the app work until ``done()``, as it would while a person watches."""
    deadline = time.monotonic() + timeout
    while not done():
        qapp.processEvents()
        time.sleep(0.01)
        assert time.monotonic() < deadline, "timed out waiting"
    qapp.processEvents()


@dataclass
class Desk:
    app: Foreman
    window: MainWindow
    prompts: ScriptedPrompts
    engine: Engine
    executor: DesktopExecutor
    qapp: QApplication
    repo: Path
    paths: AppPaths

    def use(self, name: str) -> Any:
        """The control called ``name``, which counts it as used."""
        COVERED.add(name)
        return self.window.ctx.controls[name]

    def press(self, name: str) -> None:
        button = self.use(name)
        assert button.isEnabled(), f"{name} is disabled"
        button.click()

    def go(self, page: str, target: str | None = None) -> Any:
        self.window.show_page(page, target)
        return self.window.pages[page]

    def wait(self, done: Callable[[], bool], timeout: float = 300) -> None:
        wait_for(self.qapp, done, timeout)

    def settle(self) -> None:
        """Wait until nothing is running in the background."""
        self.wait(lambda: not self.engine.jobs)

    def widget(self, page: str, name: str) -> QWidget:
        found = getattr(self.window.pages[page], name)
        assert isinstance(found, QWidget)
        return found


# Fixtures. Test modules import these, because a second conftest.py would confuse the type checker.


@pytest.fixture(name="qapp", scope="session")
def qapp_fixture() -> QApplication:
    found = QApplication.instance() or QApplication([])
    assert isinstance(found, QApplication)
    return found


@pytest.fixture(autouse=True)
def programs_fixture(monkeypatch: pytest.MonkeyPatch) -> None:
    """Drafted plans name ``python``; whether this PC has it on PATH is not the point."""
    monkeypatch.setattr("foreman.core.planning.shutil.which", lambda name: name)


@pytest.fixture(name="desk")
def desk_fixture(qapp: QApplication, paths: AppPaths, repo: Path) -> Iterator[Desk]:
    executor = DesktopExecutor()
    with Foreman.open(paths, engines=lambda _context: [executor], vault=MemoryVault()) as app:
        engine = Engine()
        prompts = ScriptedPrompts()
        window = MainWindow(Context(app, engine, prompts), poll=False)
        prompts.parent = window
        yield Desk(app, window, prompts, engine, executor, qapp, repo, paths)
        engine.stop()
        qapp.processEvents()
        window.deleteLater()
