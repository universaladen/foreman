"""Run the scheduler in its own process so a test can kill it without warning.

Usage: engine_process.py DATA_FOLDER MARKER MODE
MODE is ``attempt`` (hang while executing) or ``check`` (hang inside a check).
"""

import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))

from foreman.config.paths import AppPaths
from foreman.core.executor import Assignment
from foreman.core.scheduler import Scheduler
from foreman.service.app import Foreman
from support import ScriptedExecutor, set_value


def main() -> None:
    data, marker, mode = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]

    def work(assignment: Assignment) -> None:
        set_value(assignment.workspace, 2)
        if mode == "attempt":
            marker.write_text("working", encoding="utf-8")
            time.sleep(120)

    with Foreman.open(AppPaths(data)) as app:
        asyncio.run(Scheduler(app._orchestrator, [ScriptedExecutor(work)]).run_until_idle())


if __name__ == "__main__":
    main()
