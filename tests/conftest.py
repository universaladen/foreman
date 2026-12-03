"""Shared fixtures: real git repositories and a real Foreman data folder in temp dirs."""

import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from foreman.config.paths import AppPaths
from foreman.service.app import Foreman

PYTHON = sys.executable

# Succeeds only when app.py defines VALUE = 2.
CHECK_VALUE = (PYTHON, "-c", "import app, sys; sys.exit(0 if app.VALUE == 2 else 1)")


def git(repo: Path, *args: str) -> str:
    result = subprocess.run(  # noqa: S603
        ["git", "-c", "user.name=Test", "-c", "user.email=test@localhost", *args],  # noqa: S607
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


def make_repository(folder: Path) -> Path:
    folder.mkdir()
    git(folder, "init", "-q", "-b", "main")
    (folder / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    (folder / ".gitignore").write_text("__pycache__/\nignored.txt\n", encoding="utf-8")
    (folder / "tests").mkdir()
    (folder / "tests" / "test_app.py").write_text("# a test\n", encoding="utf-8")
    git(folder, "add", "--all")
    git(folder, "commit", "-q", "-m", "initial")
    return folder.resolve()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    return make_repository(tmp_path / "project")


@pytest.fixture
def paths(tmp_path: Path) -> AppPaths:
    return AppPaths(tmp_path / "data")


@pytest.fixture
def app(paths: AppPaths) -> Iterator[Foreman]:
    with Foreman.open(paths) as foreman:
        yield foreman
