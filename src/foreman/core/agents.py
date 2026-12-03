"""The agents Foreman knows, and what each is allowed to be asked to do."""

from collections.abc import Iterable, Sequence

from foreman.domain.agent import AgentDefinition
from foreman.domain.errors import NotFoundError, PlanError
from foreman.domain.scope import path_in_scope

_SAMPLES = ("x", "zq0")


def _within(entry: str, allowed: Sequence[str]) -> bool:
    """Whether a task scope entry lies inside an agent's allowed paths.

    A cautious check, made when a plan is loaded; the real limit is enforced on
    every change an agent makes. A plain path is tested as a file and as a folder.
    A glob is tested with two different stand-ins for its wildcards, so that a
    pattern able to match something outside the allowed paths is refused.
    """
    text = entry.removesuffix("/")
    if "*" not in text and "?" not in text:
        return path_in_scope(text, allowed) or path_in_scope(f"{text}/x", allowed)
    return all(
        path_in_scope(text.replace("**", sample).replace("*", sample).replace("?", sample), allowed)
        for sample in _SAMPLES
    )


class AgentRegistry:
    def __init__(self, definitions: Iterable[AgentDefinition]) -> None:
        self._agents = {definition.name: definition for definition in definitions}

    def replace(self, definitions: Iterable[AgentDefinition]) -> None:
        """Swap in new definitions. Everything sharing this registry sees them at once."""
        self._agents = {definition.name: definition for definition in definitions}

    def find(self, name: str) -> AgentDefinition | None:
        return self._agents.get(name)

    def get(self, name: str) -> AgentDefinition:
        found = self.find(name)
        if found is None:
            known = ", ".join(sorted(self._agents)) or "none"
            raise NotFoundError(f"no agent named '{name}'; known agents: {known}")
        return found

    def all(self) -> list[AgentDefinition]:
        return [self._agents[name] for name in sorted(self._agents)]

    def check_task(self, name: str, *, writes: bool, scope: Sequence[str]) -> None:
        """Refuse a task its agent could not be allowed to carry out."""
        try:
            agent = self.get(name)
        except NotFoundError as error:
            raise PlanError(str(error)) from None
        if not agent.enabled:
            raise PlanError(f"agent '{name}' is disabled")
        if not writes:
            return
        if not agent.can_write:
            raise PlanError(f"agent '{name}' cannot change files; make the task read-only")
        for entry in scope:
            if agent.writable_paths and not _within(entry, agent.writable_paths):
                allowed = ", ".join(agent.writable_paths)
                raise PlanError(f"agent '{name}' may only change {allowed}, not '{entry}'")
