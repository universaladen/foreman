"""The Phase 2 exit criterion: a task graph survives a forced stop and resumes."""

import asyncio
import subprocess
import time
from pathlib import Path

import pytest

from conftest import PYTHON
from foreman.config.paths import AppPaths
from foreman.core.scheduler import Scheduler
from foreman.domain.errors import FailureCategory
from foreman.domain.task import TaskStatus as S
from foreman.service.app import Foreman
from support import ScriptedExecutor, load, task_spec, tasks_by_title

ENGINE = Path(__file__).with_name("engine_process.py")

# Hangs the first time it runs, passes afterwards.
HANG_ONCE = (
    "import pathlib, sys, time\n"
    "marker = pathlib.Path(sys.argv[1])\n"
    "first = not marker.exists()\n"
    "marker.write_text('checking')\n"
    "time.sleep(120 if first else 0)\n"
)


def kill_engine_when_marked(data: Path, marker: Path, mode: str) -> None:
    engine = subprocess.Popen([PYTHON, str(ENGINE), str(data), str(marker), mode])  # noqa: S603
    try:
        deadline = time.monotonic() + 60
        while not marker.exists():
            assert engine.poll() is None, "the engine stopped before it could be killed"
            assert time.monotonic() < deadline, "the engine never reached the marker"
            time.sleep(0.05)
    finally:
        engine.kill()  # no chance to clean up, like a crash or power cut
        engine.wait(timeout=30)


@pytest.mark.parametrize("mode", ["attempt", "check"])
def test_graph_survives_a_killed_engine(
    tmp_path: Path, repo: Path, paths: AppPaths, mode: str
) -> None:
    marker = tmp_path / "marker"
    argv = [PYTHON, "-c", HANG_ONCE, str(marker)] if mode == "check" else [PYTHON, "-c", "pass"]
    check = {"description": "slow once", "run": argv}
    with Foreman.open(paths) as app:
        load(
            app,
            repo,
            task_spec("first", check=[check]),
            task_spec("second", depends_on=["first"], scope=["app.py"], check=[check]),
        )

    kill_engine_when_marked(paths.root, marker, mode)

    with Foreman.open(paths) as app:
        interrupted = tasks_by_title(app)["Task first"]
        expected = S.RUNNING if mode == "attempt" else S.VERIFYING
        assert interrupted.status is expected
        assert tasks_by_title(app)["Task second"].status is S.PENDING

        scheduler = Scheduler(app._orchestrator, [ScriptedExecutor()])
        asyncio.run(scheduler.run_until_idle())

        first = app.task_detail(interrupted.id)
        assert first.task.status is S.REVIEWING
        if mode == "attempt":
            assert len(first.runs) == 2
            assert first.runs[0].failure is not None
            assert first.runs[0].failure.category is FailureCategory.INTERRUPTED
        else:
            # Verification resumed on the same attempt and commit.
            assert len(first.runs) == 1
            assert first.evidence is not None and len(first.evidence.diffs) == 1

        assert app.review_task(interrupted.id, approved=True).task.status is S.DONE
        asyncio.run(scheduler.run_until_idle())
        second = tasks_by_title(app)["Task second"]
        assert second.status is S.REVIEWING
