"""Long operations run here, on their own thread, so the window never freezes.

The service layer is asyncio-based. One background thread owns an event loop; work is
handed to it, and the result comes back to the window's thread as a Qt signal.
"""

import asyncio
import itertools
import threading
from collections.abc import Callable, Coroutine
from concurrent.futures import Future
from typing import Any

from PySide6.QtCore import QObject, Signal

Factory = Callable[[], Coroutine[Any, Any, Any]]


class Job:
    """One piece of background work."""

    def __init__(
        self,
        number: int,
        label: str,
        on_result: Callable[[Any], None],
        on_error: Callable[[BaseException], None],
    ) -> None:
        self.number = number
        self.label = label
        self.on_result = on_result
        self.on_error = on_error
        self.future: Future[Any] | None = None

    @property
    def active(self) -> bool:
        return self.future is not None and not self.future.done()

    def cancel(self) -> None:
        """Ask the work to stop. The error callback receives ``CancelledError``."""
        if self.future is not None:
            self.future.cancel()


class Engine(QObject):
    changed = Signal()
    """The set of running jobs changed."""
    _finished = Signal(object)

    def __init__(self) -> None:
        super().__init__()
        self._numbers = itertools.count(1)
        self.jobs: dict[int, Job] = {}
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._serve, name="foreman-engine", daemon=True)
        self._thread.start()
        self._finished.connect(self._deliver)

    def _serve(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    def run(
        self,
        label: str,
        factory: Factory,
        on_result: Callable[[Any], None],
        on_error: Callable[[BaseException], None],
    ) -> Job:
        """Start ``factory()`` on the engine thread. Callbacks run on the caller's thread."""
        job = Job(next(self._numbers), label, on_result, on_error)
        self.jobs[job.number] = job
        job.future = asyncio.run_coroutine_threadsafe(factory(), self._loop)
        job.future.add_done_callback(lambda _future: self._finished.emit(job))
        self.changed.emit()
        return job

    def _deliver(self, job: Job) -> None:
        self.jobs.pop(job.number, None)
        self.changed.emit()
        assert job.future is not None  # noqa: S101 - set before the job can finish
        if job.future.cancelled():
            # concurrent.futures has its own CancelledError; callers expect asyncio's.
            job.on_error(asyncio.CancelledError())
            return
        try:
            result = job.future.result()
        except BaseException as error:
            job.on_error(error)
        else:
            job.on_result(result)

    def busy(self, label: str | None = None) -> bool:
        return any(label is None or job.label == label for job in self.jobs.values())

    def stop(self) -> None:
        """Cancel everything and shut the thread down. Called when the window closes."""
        if not self._thread.is_alive():
            return
        asyncio.run_coroutine_threadsafe(self._shutdown(), self._loop)
        self._thread.join(timeout=10)
        if not self._thread.is_alive():
            self._loop.close()

    async def _shutdown(self) -> None:
        """Cancel what is still running, wait for it to finish, then stop the loop."""
        pending = [task for task in asyncio.all_tasks() if task is not asyncio.current_task()]
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        self._loop.stop()
