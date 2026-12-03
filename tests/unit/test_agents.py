import tomllib
from importlib.metadata import EntryPoint
from pathlib import Path
from typing import Any

import pytest

from foreman.agents import loader
from foreman.agents.loader import load_agents, to_toml
from foreman.core.agents import AgentRegistry
from foreman.domain.agent import AgentDefinition, AgentLimits, ModelPreference
from foreman.domain.errors import NotFoundError, PlanError

BUILT_IN = {
    "architect": True,
    "coding": True,
    "debugging": True,
    "documentation": True,
    "project-manager": True,
    "research": True,
    "reviewer": False,
    "security": False,
    "testing": True,
}


@pytest.fixture
def registry() -> AgentRegistry:
    return AgentRegistry(load_agents().definitions)


def test_the_nine_specialists_are_built_in() -> None:
    loaded = load_agents()
    assert {a.name: a.can_write for a in loaded.definitions} == BUILT_IN
    assert loaded.problems == ()
    assert set(loaded.sources.values()) == {"built in"}
    for agent in loaded.definitions:
        assert agent.instructions.strip() and agent.description
        assert agent.enabled and not agent.model_preferences


def test_reviewers_and_auditors_cannot_change_files(registry: AgentRegistry) -> None:
    for name in ("reviewer", "security"):
        assert not registry.get(name).writable_paths
        with pytest.raises(PlanError, match="cannot change files"):
            registry.check_task(name, writes=True, scope=["src/"])
        registry.check_task(name, writes=False, scope=[])


@pytest.mark.parametrize(
    ("agent", "scope", "ok"),
    [
        ("coding", ["src/", "anything/at/all"], True),
        ("testing", ["tests/"], True),
        ("testing", ["tests/unit/test_a.py", "test_root.py", "test_*.py", "pkg/*_test.py"], True),
        ("testing", ["src/"], False),
        ("testing", ["src/test_hack.txt"], False),
        ("testing", ["tests/", "app.py"], False),
        ("testing", ["conftest.py", "web/app.spec.ts", "web/__tests__/"], True),
        ("documentation", ["docs/", "README.md", "docs/**/*.md", "CHANGELOG.md", "*.md"], True),
        ("documentation", ["src/", "*.py", "docs/../x"], False),
        ("architect", ["docs/design.md", "docs/adr/"], True),
        ("architect", ["README.md"], False),
        ("research", ["docs"], True),
        ("project-manager", ["docs/plan.md"], True),
    ],
)
def test_task_scopes_must_lie_within_the_agents_paths(
    registry: AgentRegistry, agent: str, scope: list[str], ok: bool
) -> None:
    if ok:
        registry.check_task(agent, writes=True, scope=scope)
    else:
        with pytest.raises(PlanError, match=f"agent '{agent}' may only change"):
            registry.check_task(agent, writes=True, scope=scope)


def test_unknown_and_disabled_agents_are_refused(registry: AgentRegistry) -> None:
    with pytest.raises(PlanError, match="no agent named 'ghost'; known agents: architect"):
        registry.check_task("ghost", writes=False, scope=[])
    with pytest.raises(NotFoundError):
        registry.get("ghost")
    assert registry.find("ghost") is None
    off = AgentRegistry([registry.get("coding").evolve(enabled=False)])
    with pytest.raises(PlanError, match="disabled"):
        off.check_task("coding", writes=False, scope=[])
    assert [a.name for a in registry.all()] == sorted(BUILT_IN)


# Your own files


def write(folder: Path, name: str, text: str, encoding: str = "utf-8") -> None:
    folder.mkdir(exist_ok=True)
    (folder / name).write_text(text, encoding=encoding)


NEW_AGENT = """
display_name = "Release agent"
instructions = "Prepare release notes."
allowed_actions = ["read", "write"]
writable_paths = ["docs/"]
"""


def test_a_file_changes_only_the_fields_it_sets(tmp_path: Path) -> None:
    write(
        tmp_path,
        "coding.toml",
        'extra_instructions = "Use tabs."\n'
        "[limits]\nmax_turns = 7\n"
        '[[model_preferences]]\nbackend_id = "ollama"\nmodel = "qwen3.5:4b"\n',
    )
    loaded = load_agents(tmp_path)
    coding = next(a for a in loaded.definitions if a.name == "coding")
    original = next(a for a in load_agents().definitions if a.name == "coding")
    assert coding.extra_instructions == "Use tabs."
    assert coding.instructions == original.instructions
    assert coding.limits == AgentLimits(max_turns=7)
    assert coding.model_preferences == (ModelPreference(backend_id="ollama", model="qwen3.5:4b"),)
    assert loaded.sources["coding"] == "built in, adjusted by you"
    assert loaded.problems == ()


def test_a_new_name_defines_a_new_agent(tmp_path: Path) -> None:
    write(tmp_path, "release.toml", NEW_AGENT)
    loaded = load_agents(tmp_path)
    agent = next(a for a in loaded.definitions if a.name == "release")
    assert (agent.display_name, agent.writable_paths) == ("Release agent", ("docs/",))
    assert loaded.sources["release"] == "yours"
    assert len(loaded.definitions) == 10


def test_files_made_by_windows_editors_are_read(tmp_path: Path) -> None:
    write(tmp_path, "release.toml", NEW_AGENT, encoding="utf-8-sig")
    assert any(a.name == "release" for a in load_agents(tmp_path).definitions)


@pytest.mark.parametrize(
    ("name", "text", "message"),
    [
        ("a.toml", "this is = not [valid", "a.toml"),
        ("b.toml", 'display_name = "x"', "instructions"),
        (
            "c.toml",
            NEW_AGENT.replace('["read", "write"]', '["read", "write", "command"]'),
            "not available",
        ),
        ("d.toml", 'name = "user"\n' + NEW_AGENT, "reserved"),
        ("Not A Slug.toml", NEW_AGENT, "Not A Slug"),
        ("e.toml", "x" * 200_000, "too large"),
        ("coding.toml", 'allowed_actions = ["write"]', "allowed to read"),
    ],
)
def test_a_broken_file_is_reported_and_the_agent_survives(
    tmp_path: Path, name: str, text: str, message: str
) -> None:
    write(tmp_path, name, text)
    loaded = load_agents(tmp_path)
    assert any(message in problem for problem in loaded.problems), loaded.problems
    assert {a.name for a in loaded.definitions} == set(BUILT_IN)
    assert next(a for a in loaded.definitions if a.name == "coding").can_write


def test_undecodable_files_are_reported(tmp_path: Path) -> None:
    tmp_path.joinpath("bad.toml").write_bytes(b"\xff\xfe\x00")
    assert "bad.toml" in load_agents(tmp_path).problems[0]


def test_values_in_problems_are_not_echoed(tmp_path: Path) -> None:
    write(tmp_path, "x.toml", NEW_AGENT + 'enabled = "super-secret-value"\n')
    (problem,) = load_agents(tmp_path).problems
    assert "super-secret-value" not in problem


# Plugins


def plugin_agents() -> list[dict[str, Any]]:
    return [
        {"name": "translator", "display_name": "Translator", "instructions": "Translate."},
        {"name": "coding", "display_name": "Coding 2", "instructions": "Again."},
    ]


def plugin_object() -> list[AgentDefinition]:
    return [AgentDefinition(name="auditor", display_name="Auditor", instructions="Audit.")]


def explode() -> list[Any]:
    raise RuntimeError("nope")


def test_plugins_add_agents_but_cannot_replace_built_in_ones(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    here = __name__
    group = loader.ENTRY_POINT_GROUP
    entries = [
        EntryPoint("lang", f"{here}:plugin_agents", group),
        EntryPoint("objects", f"{here}:plugin_object", group),
        EntryPoint("broken", f"{here}:explode", group),
    ]
    monkeypatch.setattr(loader, "entry_points", lambda group: entries)
    loaded = load_agents()
    assert {"translator", "auditor"} <= {a.name for a in loaded.definitions}
    assert loaded.sources["translator"] == "plugin lang"
    assert next(a for a in loaded.definitions if a.name == "coding").display_name == "Coding agent"
    assert any("already exists" in p for p in loaded.problems)
    assert any("'broken'" in p for p in loaded.problems)


# Export


def awkward(**changes: Any) -> AgentDefinition:
    return AgentDefinition(
        name="awkward",
        display_name='He said "hi"',
        description="back\\slash",
        instructions='Line one with """ quotes\nand a \\ backslash\n  indented "x"',
        extra_instructions="one line, with 'quotes'",
        allowed_actions=frozenset({"read", "write"}),
        writable_paths=("docs/", "*.md"),
        model_preferences=(
            ModelPreference(backend_id="ollama", model="qwen3.5:4b"),
            ModelPreference(backend_id="claude-code"),
        ),
        limits=AgentLimits(max_turns=5, timeout_seconds=60),
        enabled=False,
        **changes,
    )


@pytest.mark.parametrize("agent", [*load_agents().definitions, awkward()], ids=lambda a: a.name)
def test_exports_read_back_as_the_same_agent(agent: AgentDefinition) -> None:
    again = AgentDefinition.model_validate(tomllib.loads(to_toml(agent)))
    assert again == agent.evolve(instructions=agent.instructions.strip())


def test_an_exported_file_works_as_your_own(tmp_path: Path) -> None:
    write(tmp_path, "awkward.toml", to_toml(awkward()))
    loaded = load_agents(tmp_path)
    assert loaded.problems == ()
    assert next(a for a in loaded.definitions if a.name == "awkward").enabled is False
