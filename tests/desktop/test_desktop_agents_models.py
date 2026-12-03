"""Agents and Models: configuring who does the work and which engines they use."""

import tomllib
from typing import Any

import pytest
from desk import (
    Desk,
    desk_fixture,  # noqa: F401
    dismiss,
    press,
    programs_fixture,  # noqa: F401
    qapp_fixture,  # noqa: F401
)
from PySide6.QtWidgets import QLabel

from foreman.desktop.pages.agents import AgentsPage
from foreman.desktop.pages.models import ModelsPage
from foreman.desktop.widgets import select
from foreman.domain.backend import HealthState, HealthStatus
from foreman.domain.task import TaskStatus as S
from support import load, task_spec

NINE = [
    "architect",
    "coding",
    "debugging",
    "documentation",
    "project-manager",
    "research",
    "reviewer",
    "security",
    "testing",
]


def agents(desk: Desk) -> AgentsPage:
    page = desk.go("agents")
    assert isinstance(page, AgentsPage)
    return page


def models(desk: Desk) -> ModelsPage:
    page = desk.go("models")
    assert isinstance(page, ModelsPage)
    return page


def choose(page: AgentsPage | ModelsPage, key: str) -> None:
    assert select(page.table, key), f"{key} is not listed"


def saved(desk: Desk, name: str) -> dict[str, Any]:
    return tomllib.loads((desk.paths.agents / f"{name}.toml").read_text(encoding="utf-8"))


# Agents


def test_all_nine_agents_are_listed_with_where_they_came_from(desk: Desk) -> None:
    page = agents(desk)
    keys = [page.table.item(r, 0).data(0x100) for r in range(page.table.rowCount())]  # type: ignore[union-attr]
    assert keys == NINE
    assert {page.table.item(r, 4).text() for r in range(9)} == {"built in"}  # type: ignore[union-attr]
    assert page.table.currentRow() == 0


def test_configuring_an_agent_changes_it_at_once(desk: Desk) -> None:
    page = agents(desk)
    choose(page, "coding")
    desk.prompts.forms.append(
        press(
            "save",
            extra="Use tabs.",
            engines="ollama:qwen3.5:4b\nclaude-code",
            turns=12,
            enabled=False,
        )
    )
    desk.press("agents.edit")
    assert saved(desk, "coding") == {
        "enabled": False,
        "extra_instructions": "Use tabs.",
        "limits": {"max_turns": 12},
        "model_preferences": [
            {"backend_id": "ollama", "model": "qwen3.5:4b"},
            {"backend_id": "claude-code"},
        ],
    }
    agent = desk.app._agents.get("coding")
    assert not agent.enabled and agent.limits.max_turns == 12
    row = next(r for r in range(9) if page.table.item(r, 0).text().startswith("Coding"))  # type: ignore[union-attr]
    assert page.table.item(row, 0).text().endswith("(off)")  # type: ignore[union-attr]
    assert page.table.item(row, 3).text() == "ollama:qwen3.5:4b, claude-code"  # type: ignore[union-attr]
    assert page.table.item(row, 4).text() == "built in, adjusted by you"  # type: ignore[union-attr]


def test_the_form_starts_from_what_the_agent_has_now(desk: Desk) -> None:
    desk.app.agents.save_override("research", extra_instructions="Cite sources.", max_turns=9)
    page = agents(desk)
    choose(page, "research")
    desk.prompts.forms.append(dismiss)
    desk.press("agents.edit")
    shown = desk.prompts.shown[-1]
    assert shown.text("extra") == "Cite sources." and shown.value("turns") == 9
    assert shown.value("enabled") is True


def test_a_setting_that_will_not_load_is_refused_and_nothing_changes(desk: Desk) -> None:
    page = agents(desk)
    choose(page, "coding")
    desk.prompts.forms.append(press("save", engines="Not A Slug"))
    desk.press("agents.edit")
    assert "coding.toml" in desk.prompts.errors[-1][1]
    assert not (desk.paths.agents / "coding.toml").exists()


def test_closing_the_form_changes_nothing(desk: Desk) -> None:
    page = agents(desk)
    choose(page, "coding")
    desk.prompts.forms.append(dismiss)
    desk.press("agents.edit")
    assert not (desk.paths.agents / "coding.toml").exists()


def test_it_says_when_your_routing_settings_decide_the_engine(desk: Desk) -> None:
    desk.app.config.update(
        lambda s: s.evolve(routing=s.routing.evolve(agents={"coding": ("ollama:x",)}))
    )
    page = agents(desk)
    choose(page, "coding")
    desk.prompts.forms.append(dismiss)
    desk.press("agents.edit")
    intro = desk.prompts.shown[-1].findChild(QLabel)
    assert intro is not None and "routing settings currently decide" in intro.text()


def test_removing_your_changes_asks_and_then_restores_the_built_in_agent(desk: Desk) -> None:
    desk.app.agents.save_override("testing", extra_instructions="Be thorough.")
    page = agents(desk)
    choose(page, "testing")
    desk.prompts.confirms.append(False)
    desk.press("agents.reset")
    assert (desk.paths.agents / "testing.toml").exists()
    desk.prompts.confirms.append(True)
    desk.press("agents.reset")
    assert not (desk.paths.agents / "testing.toml").exists()
    assert desk.app._agents.get("testing").extra_instructions == ""


def test_removing_changes_that_were_never_made_is_explained(desk: Desk) -> None:
    page = agents(desk)
    choose(page, "testing")
    desk.prompts.confirms.append(True)
    desk.press("agents.reset")
    assert "no file for agent 'testing'" in desk.prompts.errors[-1][1]


def test_stopping_an_agent_stops_only_its_running_tasks(desk: Desk) -> None:
    load(desk.app, desk.repo, task_spec("a", title="First"))
    task = desk.app.boards()[0].tasks[0]
    desk.app.start_task(task.id)
    page = agents(desk)
    choose(page, "testing")
    desk.press("agents.stop")
    assert desk.prompts.infos[-1][1] == "Nothing is running."
    choose(page, "coding")
    desk.press("agents.stop")
    assert desk.prompts.infos[-1][1] == "Asked 1 running task(s) to stop."
    assert desk.app.task_detail(task.id).task.status is S.CANCELLED


def test_agent_buttons_need_an_agent_chosen(desk: Desk) -> None:
    page = agents(desk)
    page.table.clearSelection()
    desk.press("agents.edit")
    assert desk.prompts.errors[-1][1] == "Select an agent first."


def test_files_that_could_not_be_read_are_shown(desk: Desk) -> None:
    desk.paths.agents.mkdir(parents=True, exist_ok=True)
    (desk.paths.agents / "broken.toml").write_text("this is = not [valid", encoding="utf-8")
    desk.app.agents.reload()
    page = agents(desk)
    assert "broken.toml" in page.problems.text() and "ignored" in page.problems.text()


# Models


def listed(page: ModelsPage) -> list[str]:
    return [page.table.item(r, 0).text() for r in range(page.table.rowCount())]  # type: ignore[union-attr]


def test_claude_code_and_every_provider_are_listed(desk: Desk) -> None:
    page = models(desk)
    assert listed(page)[0] == "claude-code"
    assert {"openai", "anthropic", "deepseek", "ollama"} <= set(listed(page))
    assert page.table.currentRow() == 0


def test_adding_a_provider_lists_it_and_refuses_a_bad_name(desk: Desk) -> None:
    page = models(desk)
    desk.prompts.forms.append(press("add", name="lab", url="http://localhost:8000/v1"))
    desk.press("models.add")
    assert "lab" in listed(page)
    assert desk.app.config.current().providers["lab"].base_url == "http://localhost:8000/v1"
    desk.prompts.forms.append(press("add", name="Not A Slug!", url="http://localhost:1/v1"))
    desk.press("models.add")
    assert "not valid" in desk.prompts.errors[-1][1]


def test_removing_a_provider_asks_and_only_removes_your_own(desk: Desk) -> None:
    desk.app.config.add_provider("lab", "http://localhost:8000/v1")
    page = models(desk)
    choose(page, "lab")
    desk.prompts.confirms.append(False)
    desk.press("models.remove")
    assert "lab" in listed(page)
    desk.prompts.confirms.append(True)
    desk.press("models.remove")
    assert "lab" not in listed(page)
    choose(page, "ollama")
    desk.prompts.confirms.append(True)
    desk.press("models.remove")
    assert "built-in providers stay" in desk.prompts.errors[-1][1]


def test_a_key_is_saved_and_deleted_and_never_shown(desk: Desk) -> None:
    page = models(desk)
    choose(page, "openai")
    assert page.table.item(page.table.currentRow(), 3).text() == "missing"  # type: ignore[union-attr]
    desk.prompts.forms.append(press("save", key="  sk-" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5  "))
    desk.press("models.set_key")
    assert page.table.item(page.table.currentRow(), 3).text() == "saved"  # type: ignore[union-attr]
    assert "api.openai.com" in desk.prompts.infos[-1][1]
    assert not any("sk-" in text for _, text in desk.prompts.infos)
    desk.prompts.confirms.append(False)
    desk.press("models.delete_key")
    assert page.table.item(page.table.currentRow(), 3).text() == "saved"  # type: ignore[union-attr]
    desk.prompts.confirms.append(True)
    desk.press("models.delete_key")
    assert page.table.item(page.table.currentRow(), 3).text() == "missing"  # type: ignore[union-attr]


def test_keys_cannot_be_set_where_they_make_no_sense(desk: Desk) -> None:
    page = models(desk)
    choose(page, "claude-code")
    desk.press("models.set_key")
    assert "signs in through its own program" in desk.prompts.errors[-1][1]
    choose(page, "qwen")
    desk.prompts.forms.append(press("save", key="abc"))
    desk.press("models.set_key")
    assert "base_url" in desk.prompts.errors[-1][1]


def test_a_providers_models_can_be_listed(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    async def found(name: str) -> list[str]:
        return [f"{name}-small", f"{name}-large"]

    monkeypatch.setattr(desk.app.providers, "models", found)
    page = models(desk)
    choose(page, "ollama")
    desk.prompts.forms.append(dismiss)
    desk.press("models.list_models")
    desk.settle()
    assert desk.prompts.shown[-1].document_text() == "ollama-small\nollama-large"
    choose(page, "claude-code")
    desk.press("models.list_models")
    assert "has no key" in desk.prompts.errors[-1][1]


def test_testing_a_connection_reports_the_result(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[str, bool, str | None]] = []

    async def check(name: str, *, live: bool = False, model: str | None = None) -> HealthStatus:
        calls.append((name, live, model))
        return HealthStatus(backend_id=name, state=HealthState.HEALTHY, detail=f"{model} answered")

    monkeypatch.setattr(desk.app, "check_backend", check)
    page = models(desk)
    choose(page, "ollama")
    desk.prompts.forms.append(press("test", model="llama3.2", live=True))
    desk.press("models.test")
    desk.settle()
    assert calls == [("ollama", True, "llama3.2")]
    assert desk.prompts.infos[-1] == ("ollama: Ready", "Ready.\n\nllama3.2 answered")
    desk.prompts.forms.append(press("test"))
    desk.press("models.test")
    desk.settle()
    assert calls[-1] == ("ollama", False, None)


def test_a_failed_test_explains_itself(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    async def check(name: str, *, live: bool = False, model: str | None = None) -> HealthStatus:
        return HealthStatus(
            backend_id=name, state=HealthState.UNREACHABLE, detail="connection refused"
        )

    monkeypatch.setattr(desk.app, "check_backend", check)
    page = models(desk)
    choose(page, "ollama")
    desk.prompts.forms.append(press("test"))
    desk.press("models.test")
    desk.settle()
    assert desk.prompts.infos[-1][0] == "ollama: Cannot be reached"
    assert "connection refused" in desk.prompts.infos[-1][1]


def test_a_model_can_be_made_an_agents_first_choice(desk: Desk) -> None:
    page = models(desk)
    choose(page, "ollama")
    desk.prompts.forms.append(press("assign", agent="research", engine="ollama:qwen3.5:4b"))
    desk.press("models.assign")
    assert saved(desk, "research")["model_preferences"] == [
        {"backend_id": "ollama", "model": "qwen3.5:4b"}
    ]
    desk.prompts.forms.append(press("assign", agent="research", engine="ollama:llama3.2"))
    desk.press("models.assign")
    engines = [(p.backend_id, p.model) for p in desk.app._agents.get("research").model_preferences]
    assert engines == [("ollama", "llama3.2"), ("ollama", "qwen3.5:4b")]
    assert "research now prefers ollama:llama3.2" in desk.window.message.text()


def test_assigning_an_empty_engine_is_refused(desk: Desk) -> None:
    page = models(desk)
    choose(page, "ollama")
    desk.prompts.forms.append(press("assign", agent="research", engine="   "))
    desk.press("models.assign")
    assert "name an engine" in desk.prompts.errors[-1][1]


def test_model_buttons_need_a_row(desk: Desk) -> None:
    page = models(desk)
    page.table.clearSelection()
    desk.press("models.test")
    assert desk.prompts.errors[-1][1] == "Select a provider first."
