"""Locks that Windows releases automatically when their owner dies.

Holding a task's lock means "this process is working on it right now". A task
that looks active but whose lock is free was interrupted.
"""

import msvcrt
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path

from foreman.domain.errors import ConflictError


@contextmanager
def exclusive_lock(directory: Path, name: str) -> Iterator[None]:
    """Hold the named lock, or raise :class:`ConflictError` at once if it is taken."""
    path = directory / f"{name}.lock"
    with path.open("a+b") as handle:
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as error:
            raise ConflictError(f"{name} is being worked on by Foreman right now") from error
        try:
            yield
        finally:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


@contextmanager
def first_free_lock(directory: Path, names: Sequence[str], busy: str) -> Iterator[None]:
    """Hold whichever of ``names`` is free first: a limit shared by all processes."""
    for name in names:
        lock = exclusive_lock(directory, name)
        try:
            lock.__enter__()
        except ConflictError:
            continue
        try:
            yield
        finally:
            lock.__exit__(None, None, None)
        return
    raise ConflictError(busy)
