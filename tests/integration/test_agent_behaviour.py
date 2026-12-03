"""Agents in action: limits, summaries, collaboration and routing."""

import asyncio
import io
from pathlib import Path
from typing import Any

import pytest

from conftest import PYTHON
from foreman.config.paths import AppPaths
from foreman.core.scheduler import Scheduler
from foreman.domain.base import TaskId
from foreman.domain.errors import PlanError
from foreman.domain.task import TaskStatus as S
from foreman.service.app import Foreman
from protocols import OllamaWords
from support import ScriptedExecutor, allow, load, set_value, task_spec
from web_stub import MemoryVault, web_stub

OK = {"description": "always", "run": [PYTHON, "-c", "pass"]}
OLLAMA = OllamaWords()


def write_file(folder: Path, name: str, text: str = "x\n") -> None:
    target = folder / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def run(app: Foreman, executor: ScriptedExecutor, only: TaskId | None = None) -> None:
    asyncio.run(Scheduler(app._orchestrator, [executor]).run_until_idle(only))


class AnyAgent(ScriptedExecutor):
    """A stand-in that accepts every agent, not only the coding one."""

    def accepts(self, task: Any) -> bool:
        return True


# Plans


def test_a_plan_cannot_ask_an_agent_for_more_than_it_may_do(app: Foreman, repo: Path) -> None:
    for spec, message in (
        (task_spec(agent="testing", scope=["src/"]), "agent 'testing' may only change"),
        (task_spec(agent="reviewer"), "cannot change files"),
        (task_spec(agent="nobody"), "no agent named 'nobody'"),
    ):
        with pytest.raises(PlanError, match=message):
            load(app, repo, spec)
    assert app.boards() == []
    load(app, repo, task_spec(agent="testing", scope=["tests/test_app.py"]))


# What an agent is allowed to change


def test_the_hook_policy_carries_the_agents_paths(app: Foreman, repo: Path, tmp_path: Path) -> None:
    from foreman.security.tool_policy import ToolPolicy, decide

    policy = ToolPolicy(
        workspace=str(repo), writable=True, scope=("tests/", "app.py"), agent_scope=("tests/**",)
    )
    assert decide(policy, "Write", {"file_path": "tests/test_new.py", "content": "x"}).allow
    refused = decide(policy, "Write", {"file_path": "app.py", "content": "x"})
    assert not refused.allow and "this agent may only change" in refused.reason


def test_a_custom_agent_with_narrow_paths_is_enforced_after_the_fact(
    paths: AppPaths, repo: Path
) -> None:
    paths.agents.mkdir(parents=True)
    (paths.agents / "docs-only.toml").write_text(
        'display_name = "Docs only"\ninstructions = "Write docs."\n'
        'allowed_actions = ["read", "write"]\nwritable_paths = ["docs/**"]\n',
        encoding="utf-8",
    )
    with Foreman.open(paths) as app:
        (task,) = load(app, repo, task_spec(agent="docs-only", scope=["docs/"], check=[OK])).tasks
        executor = AnyAgent(lambda a: write_file(a.workspace, "docs/a.md"))
        run(app, executor)
        assert app.task_detail(task.id).task.status is S.REVIEWING
        assert executor.assignments[0].agent is not None
        assert executor.assignments[0].agent.writable_paths == ("docs/**",)


# Summaries, checks and collaboration


def test_the_final_message_is_recorded_and_can_be_checked(app: Foreman, repo: Path) -> None:
    checks = [{"description": "names the problem", "mentions": ["Password", "app.py"]}]
    (task,) = load(app, repo, read_only_spec_with(checks, agent="security")).tasks
    executor = AnyAgent(lambda a: None, summary="Found a hard-coded PASSWORD in app.py line 3.")
    run(app, executor)
    detail = app.task_detail(task.id)
    assert detail.task.status is S.REVIEWING
    assert detail.runs[0].summary.startswith("Found a hard-coded PASSWORD")
    assert detail.blockers == ("awaiting review",)
    assert app.review_task(task.id, approved=True).task.status is S.DONE


def read_only_spec_with(checks: list[dict[str, Any]], agent: str) -> dict[str, Any]:
    return task_spec("audit", agent=agent, writes=False, scope=[], check=checks)


def test_a_summary_that_misses_the_point_goes_back_with_the_reason(
    app: Foreman, repo: Path
) -> None:
    checks = [{"description": "names the problem", "mentions": ["password"]}]
    (task,) = load(app, repo, read_only_spec_with(checks, agent="security")).tasks
    replies = iter(["Looks fine to me.", "There is a password in app.py."])
    executor = AnyAgent(lambda a: None)
    executor.summary_for = lambda a: next(replies)
    run(app, executor)
    detail = app.task_detail(task.id)
    assert detail.task.status is S.REVIEWING
    assert detail.runs[0].summary == "Looks fine to me."
    notes = "\n".join(executor.assignments[1].feedback)
    assert "must cover 'names the problem': the summary does not mention: password" in notes
    first = detail.evidence
    assert first is not None and first.checks[-1].passed


def test_what_an_earlier_task_reported_reaches_the_next(app: Foreman, repo: Path) -> None:
    design = task_spec(
        "design",
        agent="architect",
        writes=False,
        scope=[],
        check=[{"description": "d", "mentions": ["queue"]}],
    )
    build = task_spec("build", depends_on=["design"], check=[OK])
    first, second = load(app, repo, design, build).tasks
    # Only a writing task changes files; the read-only design must not.
    executor = AnyAgent(lambda a: set_value(a.workspace, 2) if a.task.writes_files else None)
    executor.summary_for = lambda a: (
        "Use a queue between the parts." if a.agent and a.agent.name == "architect" else "built"
    )
    run(app, executor)
    assert app.task_detail(first.id).task.status is S.REVIEWING
    app.review_task(first.id, approved=True)
    run(app, executor)
    assignment = executor.assignments[-1]
    assert assignment.task.id == second.id
    assert assignment.context == (("Task design", "Use a queue between the parts."),)
    assert app.task_detail(second.id).task.status is S.REVIEWING


# Limits and switches


def test_an_agents_time_limit_tightens_the_global_one(paths: AppPaths, repo: Path) -> None:
    paths.agents.mkdir(parents=True)
    (paths.agents / "coding.toml").write_text("[limits]\ntimeout_seconds = 1\n", encoding="utf-8")
    with Foreman.open(paths) as app:
        (task,) = load(app, repo, task_spec(check=[OK])).tasks
        run(app, ScriptedExecutor(lambda a: None, delay=30, max_sessions=1))
        detail = app.task_detail(task.id)
        assert detail.runs[0].failure is not None
        assert detail.runs[0].failure.category == "timeout"
        assert "exceeded" in detail.runs[0].failure.message


def test_a_disabled_agent_is_not_run(paths: AppPaths, repo: Path) -> None:
    with Foreman.open(paths) as app:
        (task,) = load(app, repo, task_spec(check=[OK])).tasks
    (paths.agents).mkdir(parents=True)
    (paths.agents / "coding.toml").write_text("enabled = false\n", encoding="utf-8")
    with Foreman.open(paths) as app:
        executor = ScriptedExecutor()
        allow(app, task.project_id, "scripted")
        run(app, executor)
        assert executor.seen == []
        assert "disabled" in next(
            iter(Scheduler(app._orchestrator, [executor]).refused.values()), "disabled"
        )
        assert app.task_detail(task.id).task.status is S.READY
        with pytest.raises(PlanError, match="disabled"):
            load(app, repo, task_spec("again", check=[OK]))


def test_a_task_whose_agent_disappeared_is_not_run(paths: AppPaths, repo: Path) -> None:
    with Foreman.open(paths) as app:
        (task,) = load(app, repo, task_spec(check=[OK])).tasks
        app._orchestrator.agents = type(app._orchestrator.agents)([])
        scheduler = Scheduler(app._orchestrator, [ScriptedExecutor()])
        asyncio.run(scheduler.run_until_idle())
        assert "not defined" in scheduler.refused[task.id]


# Routing


def test_each_agent_can_have_its_own_model(paths: AppPaths, repo: Path) -> None:
    with web_stub() as stub:
        paths.ensure()
        paths.config_file.write_text(
            f'[routing]\ndefault = ["ollama:default-model"]\n[routing.agents]\n'
            f'security = ["ollama:from-settings"]\n[providers.ollama]\nbase_url = "{stub.url}"\n',
            encoding="utf-8",
        )
        paths.agents.mkdir()
        (paths.agents / "reviewer.toml").write_text(
            '[[model_preferences]]\nbackend_id = "ollama"\nmodel = "from-agent"\n', encoding="utf-8"
        )
        stub.routes["/api/show"] = OLLAMA.show
        with Foreman.open(paths, vault=MemoryVault()) as app:
            specs = [
                task_spec("c", agent="coding", writes=False, scope=[], check=[OK]),
                task_spec("s", agent="security", writes=False, scope=[], check=[OK]),
                task_spec("r", agent="reviewer", writes=False, scope=[], check=[OK]),
            ]
            tasks = load(app, repo, *specs).tasks
            for task in tasks:
                app.set_backend_allowed(task.project_id, "ollama", True)
            chosen = {t.agent: app.route(t.id).chosen for t in tasks}
            assert chosen == {
                "coding": "ollama:default-model",
                "security": "ollama:from-settings",
                "reviewer": "ollama:from-agent",
            }
            views = {v.definition.name: v for v in app.agents.overview()}
            assert views["security"].engines_from == "your routing settings"
            assert views["reviewer"].engines_from == "the agent's own preferences"
            assert views["coding"].engines_from == "the default routing"

            stub.replies = [OLLAMA.reply("Nothing wrong.")]
            asyncio.run(app.run(tasks[2].id))
            record = app.agents.record("reviewer")
            assert (record.attempts, record.succeeded, record.failed) == (1, 1, 0)
            assert app.task_detail(tasks[2].id).runs[0].model == "from-agent"


def test_agent_commands(
    capsys: pytest.CaptureFixture[str], paths: AppPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    from foreman.cli.main import main

    monkeypatch.setenv("FOREMAN_HOME", str(paths.root))

    def cli(*args: str, code: int = 0) -> str:
        assert main(list(args)) == code
        captured = capsys.readouterr()
        return captured.out + captured.err

    out = cli("agent", "list")
    assert "security" in out and "no (read-only)" in out and "only tests/**" in out
    shown = cli("agent", "show", "testing")
    assert "Testing agent (testing)  [built in]" in shown
    assert "attempts so far: 0" in shown and "foreman agent export testing" in shown
    exported = cli("agent", "export", "coding")
    assert 'name = "coding"' in exported
    assert "error: no agent named 'ghost'" in cli("agent", "show", "ghost", code=1)

    paths.agents.mkdir(parents=True)
    (paths.agents / "bad.toml").write_text("oops = [", encoding="utf-8")
    (paths.agents / "coding.toml").write_text(
        'extra_instructions = "Use tabs."\n', encoding="utf-8"
    )
    out = cli("agent", "list", code=1)
    assert "adjusted by you" in out and "these were ignored" in out and "bad.toml" in out
    assert "your additions:\n  Use tabs." in cli("agent", "show", "coding")


def test_plans_and_checks_show_summary_checks(
    capsys: pytest.CaptureFixture[str],
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    paths: AppPaths,
) -> None:
    from foreman.cli.main import main

    monkeypatch.setenv("FOREMAN_HOME", str(paths.root))
    plan = tmp_path / "plan.toml"
    plan.write_text(
        'objective = "Audit"\n[[task]]\nkey = "a"\ntitle = "Audit"\ndescription = "Look"\n'
        'agent = "security"\nwrites = false\n[[task.check]]\ndescription = "names it"\n'
        'mentions = ["password"]\n',
        encoding="utf-8",
    )
    assert main(["project", "add", str(repo)]) == 0
    capsys.readouterr()
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    assert main(["plan", "load", "project", str(plan), "--yes"]) == 0
    out = capsys.readouterr().out
    assert "the summary must mention ['password']" in out
    task = out.split("task_", 1)[1].split()[0]
    assert main(["task", "show", "task_" + task]) == 0
    assert "(summary must mention ['password'])" in capsys.readouterr().out
