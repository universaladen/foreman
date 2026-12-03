"""Starting the real program, not just the window."""

from pathlib import Path

import pytest
from desk import qapp_fixture  # noqa: F401
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from foreman.desktop import app as launcher
from foreman.desktop.prompts import Prompts


def test_the_app_starts_shows_its_window_and_quits_cleanly(
    qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FOREMAN_HOME", str(tmp_path / "data"))
    seen: list[str] = []

    def look() -> None:
        windows = [w for w in qapp.topLevelWidgets() if w.isVisible() and w.windowTitle()]
        seen.extend(w.windowTitle() for w in windows)
        qapp.quit()

    QTimer.singleShot(300, look)
    assert launcher.main() == 0
    assert seen == ["Foreman"]
    assert (tmp_path / "data" / "foreman.db").exists()


def test_a_problem_at_start_up_is_reported_not_raised(
    qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    broken = tmp_path / "data"
    broken.mkdir()
    (broken / "config.toml").write_text("this is = not [valid", encoding="utf-8")
    monkeypatch.setenv("FOREMAN_HOME", str(broken))
    shown: list[tuple[str, str]] = []
    monkeypatch.setattr(Prompts, "error", lambda self, title, text: shown.append((title, text)))
    assert launcher.main() == 1
    assert shown and shown[0][0] == "Foreman cannot start" and "config.toml" in shown[0][1]


def test_an_installation_can_be_checked_by_starting_and_leaving(
    qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FOREMAN_HOME", str(tmp_path / "data"))
    monkeypatch.setattr("sys.argv", ["foreman-desktop", launcher.CHECK_START])
    assert launcher.main() == 0
