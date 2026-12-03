"""The sandbox against a real Docker daemon.

Runs only when Docker is running and ``python:3.12-slim`` is already present. Nothing
here downloads anything; otherwise these tests are skipped.
"""

import asyncio
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from foreman.domain.task import TaskStatus as S
from foreman.service.app import Foreman
from support import load, set_value, task_spec

IMAGE = "python:3.12-slim"


def docker(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - fixed program and arguments
        ["docker", *args],  # noqa: S607
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def available() -> bool:
    if shutil.which("docker") is None:
        return False
    try:
        return docker("image", "inspect", IMAGE).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


pytestmark = pytest.mark.skipif(not available(), reason=f"Docker with {IMAGE} is not available")


def inside(description: str, code: str, **extra: Any) -> dict[str, Any]:
    return {"description": description, "run": ["python", "-c", code], **extra}


ISOLATION = [
    inside("work is visible", "import app; assert app.VALUE == 2"),
    inside(
        "no network",
        "import socket; s = socket.socket(); s.settimeout(3); "
        "assert s.connect_ex(('1.1.1.1', 443)) != 0",
    ),
    inside("mount is read-only", "import os; assert os.statvfs('/src').f_flag & os.ST_RDONLY"),
    inside(
        "unprivileged, read-only root",
        "import os; assert os.getuid() == 65534 and os.statvfs('/').f_flag & os.ST_RDONLY",
    ),
    inside(
        "no capabilities, no new privileges",
        "s = dict(l.split(':', 1) for l in open('/proc/self/status')); "
        "assert int(s['CapEff'], 16) == 0 and s['NoNewPrivs'].strip() == '1'",
    ),
    inside("writes stay inside", "open('made_in_sandbox.txt', 'w').write('x')"),
]


def submit(app: Foreman, repo: Path, *checks: dict[str, Any]) -> str:
    (task,) = load(app, repo, task_spec(check=list(checks))).tasks
    app.set_sandbox(app.projects()[0].name, IMAGE)
    detail = app.start_task(task.id)
    assert detail.workspace is not None
    set_value(detail.workspace, 2)
    asyncio.run(app.submit_task(task.id))
    return task.id


def containers() -> str:
    return docker("ps", "-a", "--filter", "name=foreman-", "--format", "{{.Names}}").stdout.strip()


def test_a_real_container_is_isolated(app: Foreman, repo: Path, tmp_path: Path) -> None:
    task = submit(app, repo, *ISOLATION)
    detail = app.task_detail(task)
    assert detail.evidence is not None
    failed = [c.output_excerpt for c in detail.evidence.checks if not c.passed]
    assert failed == [] and detail.task.status is S.REVIEWING
    assert not list(tmp_path.rglob("made_in_sandbox.txt"))
    assert containers() == ""


def test_a_real_overrunning_container_is_stopped(app: Foreman, repo: Path) -> None:
    task = submit(app, repo, inside("sleeps", "import time; time.sleep(600)", timeout_seconds=8))
    detail = app.task_detail(task)
    assert detail.task.status is S.REWORK
    assert detail.evidence is not None
    assert "stopped after 8 seconds" in detail.evidence.checks[-1].output_excerpt
    assert containers() == ""
