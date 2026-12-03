"""Look at agents: what they may do, where they come from, who is working."""

import tomllib
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from foreman.agents.loader import LoadedAgents, load_agents, to_toml
from foreman.config.settings import Settings
from foreman.config.tomlw import dumps
from foreman.core.agents import AgentRegistry
from foreman.domain.agent import AgentDefinition
from foreman.domain.base import MANUAL_BACKEND
from foreman.domain.errors import ConfigError
from foreman.domain.run import RunStatus
from foreman.domain.task import TaskStatus
from foreman.persistence.database import Database


def preferences_for(settings: Settings, registry: AgentRegistry) -> dict[str, tuple[str, ...]]:
    """Each agent's engines in order: your routing, else its own, else the default.

    Agents with neither are left out, which means the default applies.
    """
    order: dict[str, tuple[str, ...]] = {}
    for agent in registry.all():
        if agent.name in settings.routing.agents:
            order[agent.name] = settings.routing.agents[agent.name]
        elif agent.model_preferences:
            order[agent.name] = tuple(str(p) for p in agent.model_preferences)
    return order


@dataclass(frozen=True)
class AgentView:
    definition: AgentDefinition
    source: str
    engines: tuple[str, ...]
    engines_from: str
    """``your routing``, ``the agent's own preferences`` or ``the default``."""
    working_on: int
    """Tasks it is working on right now."""


@dataclass(frozen=True)
class AgentRecord:
    view: AgentView
    attempts: int
    succeeded: int
    failed: int


class AgentService:
    def __init__(
        self,
        loaded: LoadedAgents,
        registry: AgentRegistry,
        settings: Settings,
        database: Database,
        folder: Path | None = None,
    ) -> None:
        self._loaded = loaded
        self._registry = registry
        self._settings = settings
        self._database = database
        self._folder = folder

    def use_settings(self, settings: Settings) -> None:
        self._settings = settings

    def reload(self) -> None:
        """Read the agent files again and make every part of Foreman use the result."""
        self._loaded = load_agents(self._folder)
        self._registry.replace(self._loaded.definitions)

    @property
    def problems(self) -> tuple[str, ...]:
        return self._loaded.problems

    def _view(self, agent: AgentDefinition, busy: Counter[str]) -> AgentView:
        routing = self._settings.routing
        if agent.name in routing.agents:
            engines, origin = routing.agents[agent.name], "your routing settings"
        elif agent.model_preferences:
            engines = tuple(str(p) for p in agent.model_preferences)
            origin = "the agent's own preferences"
        else:
            engines, origin = routing.default, "the default routing"
        return AgentView(agent, self._loaded.sources[agent.name], engines, origin, busy[agent.name])

    def _busy(self) -> Counter[str]:
        with self._database.read() as session:
            return Counter(
                task.agent for task in session.tasks() if task.status is TaskStatus.RUNNING
            )

    def overview(self) -> list[AgentView]:
        busy = self._busy()
        return [self._view(agent, busy) for agent in self._registry.all()]

    def record(self, name: str) -> AgentRecord:
        """The agent and how its attempts have gone, from what Foreman recorded."""
        agent = self._registry.get(name)
        with self._database.read() as session:
            runs = [
                r for r in session.all_runs() if r.agent == name and r.backend_id != MANUAL_BACKEND
            ]
        return AgentRecord(
            self._view(agent, self._busy()),
            len(runs),
            sum(r.status is RunStatus.SUCCEEDED for r in runs),
            sum(r.status is RunStatus.FAILED for r in runs),
        )

    def export(self, name: str) -> str:
        return to_toml(self._registry.get(name))

    def _file(self, name: str) -> Path:
        if self._folder is None:
            raise ConfigError("this Foreman has no folder for your own agent files")
        return self._folder / f"{name}.toml"

    def save_override(
        self,
        name: str,
        *,
        enabled: bool | None = None,
        extra_instructions: str | None = None,
        preferences: Sequence[str] | None = None,
        max_turns: int | None = None,
    ) -> AgentDefinition:
        """Change an agent by writing your own file for it, and use the change at once.

        Only what you pass is changed; an empty value removes that setting from the file.
        If the file would not load, it is put back as it was and the reason is raised.
        """
        self._registry.get(name)  # unknown names are refused
        path = self._file(name)
        before = path.read_bytes() if path.exists() else None
        data: dict[str, Any] = tomllib.loads(before.decode("utf-8-sig")) if before else {}
        if enabled is not None:
            data["enabled"] = enabled
        if extra_instructions is not None:
            if extra_instructions.strip():
                data["extra_instructions"] = extra_instructions.strip()
            else:
                data.pop("extra_instructions", None)
        if preferences is not None:
            entries = [item.strip() for item in preferences if item.strip()]
            if entries:
                data["model_preferences"] = [_preference(item) for item in entries]
            else:
                data.pop("model_preferences", None)
        if max_turns is not None:
            limits = dict(data.get("limits", {}))
            if max_turns > 0:
                limits["max_turns"] = max_turns
            else:
                limits.pop("max_turns", None)
            if limits:
                data["limits"] = limits
            else:
                data.pop("limits", None)
        self._folder_exists()
        path.write_text(dumps(data), encoding="utf-8")
        loaded = load_agents(self._folder)
        if broken := [problem for problem in loaded.problems if problem.startswith(path.name)]:
            if before is None:
                path.unlink()
            else:
                path.write_bytes(before)
            raise ConfigError(broken[0])
        self._loaded = loaded
        self._registry.replace(loaded.definitions)
        return self._registry.get(name)

    def assign(self, name: str, preference: str) -> AgentDefinition:
        """Make ``backend[:model]`` this agent's first choice, keeping its other choices."""
        agent = self._registry.get(name)
        entry = preference.strip()
        if not entry:
            raise ConfigError("name an engine, for example ollama:qwen3.5:4b")
        others = [str(p) for p in agent.model_preferences if str(p) != entry]
        return self.save_override(name, preferences=[entry, *others])

    def reset(self, name: str) -> None:
        """Remove your changes to an agent. One you created yourself is removed."""
        path = self._file(name)
        if not path.exists():
            raise ConfigError(f"you have no file for agent '{name}'")
        path.unlink()
        self.reload()

    def _folder_exists(self) -> None:
        if self._folder is not None:
            self._folder.mkdir(parents=True, exist_ok=True)


def _preference(text: str) -> dict[str, str]:
    backend, _, model = text.partition(":")
    return (
        {"backend_id": backend.strip(), "model": model.strip()}
        if model.strip()
        else {"backend_id": backend.strip()}
    )
