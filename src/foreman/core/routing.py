"""Which engines may attempt a task, in order of preference.

Choice is explicit: your configured order, never one model picking another.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from foreman.core.executor import Executor
from foreman.domain.task import Task


@dataclass(frozen=True)
class RoutePlan:
    executors: tuple[Executor, ...]
    """Best first."""
    unusable: tuple[tuple[str, str], ...] = ()
    """Preferences that could not be set up, each with the reason."""


class Router(Protocol):
    def plan(self, task: Task) -> RoutePlan: ...


class ListRouter:
    """A fixed list of engines."""

    def __init__(self, executors: Sequence[Executor]) -> None:
        self._executors = tuple(executors)

    def plan(self, task: Task) -> RoutePlan:
        return RoutePlan(tuple(e for e in self._executors if e.accepts(task)))


Build = Callable[[str], Executor | str]
"""Turn a preference such as ``ollama:llama3.2`` into an engine, or explain why not."""


class PreferenceRouter:
    def __init__(
        self,
        default: Sequence[str],
        by_agent: Mapping[str, Sequence[str]],
        build: Build,
    ) -> None:
        self._default = tuple(default)
        self._by_agent = {agent: tuple(order) for agent, order in by_agent.items()}
        self._build = build
        self._built: dict[str, Executor | str] = {}

    def plan(self, task: Task) -> RoutePlan:
        executors: list[Executor] = []
        unusable: list[tuple[str, str]] = []
        for preference in self._by_agent.get(task.agent, self._default):
            if preference not in self._built:
                self._built[preference] = self._build(preference)
            built = self._built[preference]
            if isinstance(built, str):
                unusable.append((preference, built))
            elif built.accepts(task):
                executors.append(built)
        return RoutePlan(tuple(executors), tuple(unusable))
