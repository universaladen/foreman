"""Load agent definitions from three places, later ones adjusting earlier ones.

1. Built in: TOML files shipped with Foreman.
2. Plugins: packages in the ``foreman.agents`` entry point group.
3. Yours: ``*.toml`` files in the data folder's ``agents`` folder. A file named
   after an existing agent changes only the fields it sets; a new name defines a
   new agent and must set every required field.

A problem in a file you or a plugin supplied is reported, not fatal: the agent
keeps its earlier definition.
"""

import json
import logging
import tomllib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from importlib import resources
from importlib.metadata import entry_points
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from foreman.domain.agent import SUPPORTED_ACTIONS, AgentDefinition
from foreman.domain.errors import ConfigError

log = logging.getLogger(__name__)

ENTRY_POINT_GROUP = "foreman.agents"
_MAX_FILE_BYTES = 100_000

BUILT_IN = "built in"
YOURS = "yours"


@dataclass(frozen=True)
class LoadedAgents:
    definitions: tuple[AgentDefinition, ...]
    sources: dict[str, str]
    """Where each agent came from; a built-in agent you changed says so."""
    problems: tuple[str, ...]


def _problems(error: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(str(part) for part in item['loc']) or 'file'}: {item['msg']}"
        for item in error.errors(include_input=False, include_url=False)
    )


def _validated(data: Mapping[str, Any]) -> AgentDefinition:
    definition = AgentDefinition.model_validate(dict(data))
    if unsupported := definition.allowed_actions - SUPPORTED_ACTIONS:
        names = ", ".join(sorted(action.value for action in unsupported))
        raise ValueError(f"the actions '{names}' are not available until approvals exist")
    return definition


def _read_toml(text: str) -> dict[str, Any]:
    return tomllib.loads(text)


def _built_in() -> dict[str, dict[str, Any]]:
    found = {}
    folder = resources.files("foreman.agents.definitions")
    for item in sorted(folder.iterdir(), key=lambda entry: entry.name):
        if not item.name.endswith(".toml"):
            continue
        try:
            data = _read_toml(item.read_text(encoding="utf-8-sig"))
            definition = _validated(data)
        except (tomllib.TOMLDecodeError, ValidationError, ValueError) as error:
            # Shipped files must be right; this is a bug in Foreman, not in your setup.
            raise ConfigError(f"built-in agent file {item.name} is invalid: {error}") from None
        found[definition.name] = data
    return found


def _plugin_agents(
    raw: dict[str, dict[str, Any]], sources: dict[str, str], problems: list[str]
) -> None:
    for entry in entry_points(group=ENTRY_POINT_GROUP):
        try:
            produced: Iterable[Any] = entry.load()()
            for item in produced:
                data = item.model_dump(mode="json") if isinstance(item, AgentDefinition) else item
                definition = _validated(data)
                if definition.name in raw:
                    problems.append(
                        f"plugin '{entry.name}': agent '{definition.name}' already exists"
                    )
                    continue
                raw[definition.name] = dict(data)
                sources[definition.name] = f"plugin {entry.name}"
        except Exception as error:
            log.exception("could not load agent plugin '%s'", entry.name)
            problems.append(f"plugin '{entry.name}': {type(error).__name__}")


def _user_agents(
    folder: Path, raw: dict[str, dict[str, Any]], sources: dict[str, str], problems: list[str]
) -> None:
    for path in sorted(folder.glob("*.toml")):
        try:
            if path.stat().st_size > _MAX_FILE_BYTES:
                raise ValueError("the file is too large")
            data = _read_toml(path.read_text(encoding="utf-8-sig"))
            name = str(data.setdefault("name", path.stem))
            merged = {**raw.get(name, {}), **data}
            _validated(merged)
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError, ValueError) as error:
            reason = _problems(error) if isinstance(error, ValidationError) else str(error)
            problems.append(f"{path.name}: {reason}")
            continue
        raw[name] = merged
        sources[name] = f"{sources[name]}, adjusted by you" if name in sources else YOURS


def load_agents(user_folder: Path | None = None) -> LoadedAgents:
    raw = _built_in()
    sources = dict.fromkeys(raw, BUILT_IN)
    problems: list[str] = []
    _plugin_agents(raw, sources, problems)
    if user_folder is not None and user_folder.is_dir():
        _user_agents(user_folder, raw, sources, problems)
    for problem in problems:
        log.warning("agent definition problem: %s", problem)
    definitions = tuple(_validated(raw[name]) for name in sorted(raw))
    return LoadedAgents(definitions, sources, tuple(problems))


def to_toml(definition: AgentDefinition) -> str:
    """The definition as a TOML file you can save, edit and keep in your agents folder."""

    def text(value: str) -> str:
        if "\n" not in value:
            return json.dumps(value)
        escaped = value.replace("\\", "\\\\").replace('"""', '\\"\\"\\"')
        return f'"""\n{escaped.strip()}\n"""'

    def array(values: Iterable[str]) -> str:
        return "[" + ", ".join(json.dumps(value) for value in values) + "]"

    lines = [
        f"name = {json.dumps(definition.name)}",
        f"display_name = {json.dumps(definition.display_name)}",
        f"description = {json.dumps(definition.description)}",
        f"enabled = {str(definition.enabled).lower()}",
        f"allowed_actions = {array(sorted(a.value for a in definition.allowed_actions))}",
        f"writable_paths = {array(definition.writable_paths)}",
        f"extra_instructions = {text(definition.extra_instructions)}",
        f"instructions = {text(definition.instructions)}",
    ]
    limits = definition.limits
    if limits.max_turns or limits.timeout_seconds:
        lines += ["", "[limits]"]
        if limits.max_turns:
            lines.append(f"max_turns = {limits.max_turns}")
        if limits.timeout_seconds:
            lines.append(f"timeout_seconds = {limits.timeout_seconds}")
    for preference in definition.model_preferences:
        lines += ["", "[[model_preferences]]", f"backend_id = {json.dumps(preference.backend_id)}"]
        if preference.model:
            lines.append(f"model = {json.dumps(preference.model)}")
    return "\n".join(lines) + "\n"
