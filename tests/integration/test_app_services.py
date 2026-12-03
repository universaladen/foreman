"""The service operations the desktop app is built on."""

import asyncio
import re
import tomllib
from pathlib import Path

import pytest

from foreman.config.paths import AppPaths
from foreman.core.scheduler import Scheduler
from foreman.domain.errors import ConfigError, NotFoundError, PlanError
from foreman.domain.task import TaskStatus as S
from foreman.service.app import Foreman
from support import ScriptedExecutor, load, task_spec

# Settings: saved, validated and used at once


def test_a_settings_change_is_saved_and_used_immediately(app: Foreman, paths: AppPaths) -> None:
    app.config.update(lambda s: s.evolve(limits=s.limits.evolve(max_parallel_runs=5)))
    assert app.settings.limits.max_parallel_runs == 5
    assert app._orchestrator.limits.max_parallel_runs == 5
    saved = tomllib.loads(paths.config_file.read_text(encoding="utf-8"))
    assert saved == {"limits": {"max_parallel_runs": 5}}


def test_memory_settings_take_effect_on_the_next_attempt(app: Foreman, repo: Path) -> None:
    app.config.update(lambda s: s.evolve(memory=s.memory.evolve(enabled=False)))
    load(app, repo, task_spec("a"))
    asyncio.run(Scheduler(app._orchestrator, [ScriptedExecutor()]).run_until_idle())
    task = next(t for b in app.boards() for t in b.tasks)
    app.review_task(task.id, approved=True)
    assert app.memory.entries(app.projects()[0].name) == []


def test_invalid_settings_leave_everything_as_it_was(app: Foreman, paths: AppPaths) -> None:
    app.config.update(lambda s: s.evolve(limits=s.limits.evolve(max_parallel_runs=3)))
    before = paths.config_file.read_text(encoding="utf-8")
    with pytest.raises(ConfigError, match=r"not valid.*max_parallel_runs"):
        app.config.update(lambda s: s.evolve(limits=s.limits.evolve(max_parallel_runs=99)))
    assert paths.config_file.read_text(encoding="utf-8") == before
    assert app.settings.limits.max_parallel_runs == 3


def test_changes_build_on_what_is_in_the_file_now(app: Foreman, paths: AppPaths) -> None:
    paths.config_file.write_text("[limits]\ntask_max_attempts = 7\n", encoding="utf-8")
    app.config.update(lambda s: s.evolve(memory=s.memory.evolve(max_entries=3)))
    saved = tomllib.loads(paths.config_file.read_text(encoding="utf-8"))
    assert saved["limits"] == {"task_max_attempts": 7} and saved["memory"] == {"max_entries": 3}
    assert (paths.root / "config.toml.bak").exists()


def test_providers_can_be_added_and_removed(app: Foreman) -> None:
    app.config.add_provider("lab", "http://localhost:8000/v1")
    added = {p.name: p for p in app.providers.overview()}["lab"]
    assert added.base_url == "http://localhost:8000/v1"
    with pytest.raises(ConfigError, match="already configured"):
        app.config.add_provider("lab", "http://localhost:9/v1")
    app.config.remove_provider("lab")
    assert "lab" not in {p.name for p in app.providers.overview()}
    with pytest.raises(NotFoundError, match="built-in providers stay"):
        app.config.remove_provider("ollama")
    with pytest.raises(ConfigError, match="not valid"):
        app.config.add_provider("Not A Slug!", "http://localhost:1/v1")


# Agents: your own file, used at once


def engines_of(app: Foreman, name: str) -> tuple[str, ...]:
    return app.agents.record(name).view.engines


def test_assigning_engines_to_an_agent_writes_its_file_and_takes_effect(
    app: Foreman, paths: AppPaths
) -> None:
    app.agents.save_override("coding", preferences=["ollama:qwen3.5:4b", "claude-code"])
    assert engines_of(app, "coding") == ("ollama:qwen3.5:4b", "claude-code")
    saved = tomllib.loads((paths.agents / "coding.toml").read_text(encoding="utf-8"))
    assert saved["model_preferences"] == [
        {"backend_id": "ollama", "model": "qwen3.5:4b"},
        {"backend_id": "claude-code"},
    ]
    assert app.agents.record("coding").view.source == "built in, adjusted by you"
    app.agents.save_override("coding", preferences=[])
    assert engines_of(app, "coding") == app.settings.routing.default


def test_each_setting_is_changed_on_its_own(app: Foreman, paths: AppPaths) -> None:
    app.agents.save_override("research", extra_instructions="  Cite sources.  ", max_turns=9)
    app.agents.save_override("research", enabled=False)
    saved = tomllib.loads((paths.agents / "research.toml").read_text(encoding="utf-8"))
    assert saved == {
        "extra_instructions": "Cite sources.",
        "limits": {"max_turns": 9},
        "enabled": False,
    }
    agent = app._agents.get("research")
    assert not agent.enabled and agent.extra_instructions == "Cite sources."
    app.agents.save_override("research", extra_instructions="", max_turns=0, enabled=True)
    assert tomllib.loads((paths.agents / "research.toml").read_text(encoding="utf-8")) == {
        "enabled": True
    }


def test_a_disabled_agent_is_refused_by_plans_straight_away(app: Foreman, repo: Path) -> None:
    app.agents.save_override("coding", enabled=False)
    with pytest.raises(PlanError, match="disabled"):
        load(app, repo, task_spec("a"))
    app.agents.save_override("coding", enabled=True)
    load(app, repo, task_spec("a"))


def test_a_change_that_would_not_load_is_undone(app: Foreman, paths: AppPaths) -> None:
    with pytest.raises(ConfigError, match=re.escape("coding.toml")):
        app.agents.save_override("coding", preferences=["Not A Slug"])
    assert not (paths.agents / "coding.toml").exists()
    app.agents.save_override("coding", extra_instructions="Use tabs.")
    good = (paths.agents / "coding.toml").read_text(encoding="utf-8")
    with pytest.raises(ConfigError, match=re.escape("coding.toml")):
        app.agents.save_override("coding", preferences=["Not A Slug"])
    assert (paths.agents / "coding.toml").read_text(encoding="utf-8") == good
    assert app._agents.get("coding").extra_instructions == "Use tabs."


def test_unknown_agents_are_refused(app: Foreman) -> None:
    with pytest.raises(NotFoundError, match="no agent named 'ghost'"):
        app.agents.save_override("ghost", enabled=False)


def test_resetting_an_agent_removes_your_changes(app: Foreman, paths: AppPaths) -> None:
    app.agents.save_override("testing", extra_instructions="Be thorough.")
    app.agents.reset("testing")
    assert not (paths.agents / "testing.toml").exists()
    assert app._agents.get("testing").extra_instructions == ""
    with pytest.raises(ConfigError, match="no file for agent 'testing'"):
        app.agents.reset("testing")


def test_stopping_an_agent_cancels_its_running_tasks(app: Foreman, repo: Path) -> None:
    load(app, repo, task_spec("a"))
    task = next(t for b in app.boards() for t in b.tasks)
    app.start_task(task.id)
    assert app.task_detail(task.id).task.status is S.RUNNING
    other = app.stop_agent("testing")
    assert other == [] and app.task_detail(task.id).task.status is S.RUNNING
    (stopped,) = app.stop_agent("coding")
    assert stopped.id == task.id
    assert app.task_detail(task.id).task.status is S.CANCELLED
    with pytest.raises(NotFoundError):
        app.stop_agent("ghost")


# The dashboard


def test_the_dashboard_counts_real_work_and_ignores_plan_drafts(app: Foreman, repo: Path) -> None:
    empty = app.dashboard.overview()
    assert (empty.projects, empty.tasks, empty.done, empty.running, empty.waiting) == (
        0,
        0,
        0,
        (),
        (),
    )
    load(app, repo, task_spec("a", title="First"), task_spec("b", title="Second", depends_on=["a"]))
    asyncio.run(Scheduler(app._orchestrator, [ScriptedExecutor()]).run_until_idle())
    seen = app.dashboard.overview()
    assert (seen.projects, seen.objectives, seen.tasks, seen.done) == (1, 1, 2, 0)
    (waiting,) = seen.waiting
    assert waiting.task.title == "First" and waiting.why == "ready for your review"
    assert seen.by_status[S.REVIEWING] == 1 and seen.by_status[S.PENDING] == 1
    assert seen.recent and seen.recent[-1][0] == app.dashboard.latest_event()
    app.review_task(waiting.task.id, approved=True)
    assert app.dashboard.overview().done == 1


def test_running_work_is_listed_with_its_engine_and_age(app: Foreman, repo: Path) -> None:
    load(app, repo, task_spec("a", title="Working"))
    task = next(t for b in app.boards() for t in b.tasks)
    app.start_task(task.id)
    (running,) = app.dashboard.running()
    assert running.task.title == "Working" and running.project == app.projects()[0].name
    assert running.attempt == 1 and running.engine == ""  # a hand-started attempt has no engine
    assert [r.task.id for r in app.dashboard.running(task_id=task.id)] == [task.id]
    assert app.dashboard.overview().running[0].task.id == task.id


def test_the_event_number_moves_when_anything_happens(app: Foreman, repo: Path) -> None:
    before = app.dashboard.latest_event()
    app.add_project(repo)
    assert app.dashboard.latest_event() > before
