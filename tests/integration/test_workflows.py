"""Phase 7: a plan is drafted by an agent, run end to end, and reported."""

import asyncio
import builtins
import re
from collections.abc import Iterator, Sequence
from pathlib import Path

import pytest

from foreman.cli.main import main
from foreman.config.paths import AppPaths
from foreman.core.executor import Assignment
from foreman.core.routing import ListRouter
from foreman.core.scheduler import Scheduler
from foreman.domain.errors import ConflictError, PlanError
from foreman.domain.task import Task
from foreman.domain.task import TaskStatus as S
from foreman.service.app import Foreman
from foreman.service.engines import Engines
from support import ScriptedExecutor, allow, load, task_spec

PLAN = """\
objective = "Raise the value"

[[task]]
key = "raise"
title = "Raise the value"
description = "Set VALUE to 2 in app.py"
agent = "coding"
writes = true
scope = ["app.py"]

[[task.check]]
description = "value is 2"
run = ["python", "-c", "import app; assert app.VALUE == 2"]
"""


@pytest.fixture(autouse=True)
def programs_exist(monkeypatch: pytest.MonkeyPatch) -> None:
    """Plans in these tests name ``python``; whether this PC has it on PATH is not the point."""
    monkeypatch.setattr("foreman.core.planning.shutil.which", lambda name: name)


def reply(plan: str = PLAN) -> str:
    return f"Here is my plan.\n\n```toml\n{plan}```\n"


class Planner(ScriptedExecutor):
    """An engine that answers planning tasks with scripted replies, one per attempt."""

    def __init__(self, replies: Sequence[str]) -> None:
        super().__init__(action=lambda assignment: None)
        self.replies = list(replies)
        self.summary_for = self._next

    def accepts(self, task: Task) -> bool:
        return True

    def _next(self, assignment: Assignment) -> str:
        return self.replies[min(len(self.assignments), len(self.replies)) - 1]


def draft(app: Foreman, repo: Path, planner: Planner, goal: str = "Raise the value") -> object:
    project = app.projects()[0] if app.projects() else app.add_project(repo)
    allow(app, project.id, planner.backend_id)
    app._engines.fixed = (planner,)
    return asyncio.run(app.draft_plan(project.name, goal))


@pytest.fixture
def planning_app(paths: AppPaths) -> Iterator[Foreman]:
    with Foreman.open(paths) as app:
        yield app


# Drafting


def test_a_usable_plan_comes_back_and_can_be_loaded(planning_app: Foreman, repo: Path) -> None:
    planner = Planner([reply()])
    result = draft(planning_app, repo, planner)
    assert result.attempts == 1 and result.plan.task[0].key == "raise"  # type: ignore[attr-defined]
    planning_app.finish_draft(result.task_id, keep=True)  # type: ignore[attr-defined]
    board = planning_app.create_objective(planning_app.projects()[0].id, result.plan)  # type: ignore[attr-defined]
    assert [t.title for t in board.tasks] == ["Raise the value"]
    detail = planning_app.task_detail(result.task_id)  # type: ignore[attr-defined]
    assert detail.task.status is S.DONE


def test_the_agent_is_told_what_a_plan_needs_and_what_it_may_use(
    planning_app: Foreman, repo: Path
) -> None:
    planner = Planner([reply()])
    draft(planning_app, repo, planner, goal="Add a login page")
    prompt_task = planner.assignments[0].task
    assert prompt_task.agent == "project-manager" and not prompt_task.writes_files
    assert "Add a login page" in prompt_task.description
    assert "- reviewer (read-only)" in prompt_task.description


def test_a_reply_that_is_not_a_plan_is_sent_back_with_the_reason(
    planning_app: Foreman, repo: Path
) -> None:
    planner = Planner(["I would start by reading the code.", reply()])
    result = draft(planning_app, repo, planner)
    assert result.attempts == 2  # type: ignore[attr-defined]
    assert any("There is no plan" in note for note in planner.assignments[1].feedback)


def test_an_unsafe_check_is_sent_back_and_never_accepted(planning_app: Foreman, repo: Path) -> None:
    unsafe = PLAN.replace('run = ["python"', 'run = ["powershell"')
    planner = Planner([reply(unsafe), reply()])
    result = draft(planning_app, repo, planner)
    assert any("may not run 'powershell'" in note for note in planner.assignments[1].feedback)
    assert result.plan.task[0].check[0].run[0] == "python"  # type: ignore[attr-defined]


def test_an_agent_that_never_makes_a_plan_is_stopped_and_cleaned_up(
    planning_app: Foreman, repo: Path
) -> None:
    planner = Planner(["no plan here"])
    with pytest.raises(PlanError, match="no usable plan was drafted: There is no plan"):
        draft(planning_app, repo, planner)
    assert len(planner.assignments) == 3
    draft_tasks = [t for b in planning_app.boards() for t in b.tasks]
    assert [t.status for t in draft_tasks] == [S.CANCELLED]


def test_a_draft_you_decline_is_discarded(planning_app: Foreman, repo: Path) -> None:
    result = draft(planning_app, repo, Planner([reply()]))
    planning_app.finish_draft(result.task_id, keep=False)  # type: ignore[attr-defined]
    assert planning_app.task_detail(result.task_id).task.status is S.CANCELLED  # type: ignore[attr-defined]


# The command line


@pytest.fixture
def home(paths: AppPaths, monkeypatch: pytest.MonkeyPatch) -> AppPaths:
    monkeypatch.setenv("FOREMAN_HOME", str(paths.root))
    return paths


def use_engine(monkeypatch: pytest.MonkeyPatch, executor: ScriptedExecutor) -> None:
    executor.backend_id = "claude-code"
    monkeypatch.setattr(Engines, "router", lambda self, using=None: ListRouter((executor,)))


def cli(capsys: pytest.CaptureFixture[str], *args: str, code: int = 0) -> str:
    assert main(list(args)) == code, capsys.readouterr()
    captured = capsys.readouterr()
    return captured.out + captured.err


def test_draft_review_load_run_and_report_from_the_command_line(
    home: AppPaths,
    repo: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    planner = Planner([reply()])
    use_engine(monkeypatch, planner)
    out = tmp_path / "my-plan.toml"
    cli(capsys, "project", "add", str(repo), "--name", "shop")
    cli(capsys, "project", "allow", "shop", "claude-code")

    shown = cli(
        capsys, "plan", "draft", "shop", "Raise", "the", "value", "--out", str(out), "--yes"
    )
    assert "Raise the value" in shown and "A model wrote this plan" in shown
    assert out.read_text(encoding="utf-8") == PLAN

    loaded = cli(capsys, "plan", "load", "shop", str(out), "--yes")
    assert "Raise the value" in loaded

    worker = ScriptedExecutor()
    use_engine(monkeypatch, worker)
    cli(capsys, "run")
    status = cli(capsys, "status")
    waiting = re.search(r"(task_\w+)\s+reviewing", status)
    task_id = waiting.group(1) if waiting else ""
    assert task_id
    cli(capsys, "task", "review", task_id, "--approve")

    text = cli(capsys, "report")
    assert "# Raise the value" in text and "1 of 1 tasks done" in text
    assert "- Check [passed]: value is 2 (command)" in text
    assert "Files changed: app.py" in text and "Review: approved by you" in text
    assert "Everything is done" in text and "git merge foreman/" in text
    written = tmp_path / "report.md"
    assert "report written" in cli(capsys, "report", "--out", str(written))
    assert written.read_text(encoding="utf-8") == text


def test_declining_a_draft_saves_nothing(
    home: AppPaths,
    repo: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_engine(monkeypatch, Planner([reply()]))
    monkeypatch.setattr(builtins, "input", lambda _="": "n")
    cli(capsys, "project", "add", str(repo), "--name", "shop")
    cli(capsys, "project", "allow", "shop", "claude-code")
    out = tmp_path / "plan.toml"
    assert "discarded" in cli(capsys, "plan", "draft", "shop", "x", "--out", str(out), code=1)
    assert not out.exists()


def test_an_existing_file_is_not_overwritten_and_costs_nothing(
    home: AppPaths,
    repo: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    planner = Planner([reply()])
    use_engine(monkeypatch, planner)
    cli(capsys, "project", "add", str(repo), "--name", "shop")
    out = tmp_path / "plan.toml"
    out.write_text("keep me", encoding="utf-8")
    assert "already exists" in cli(capsys, "plan", "draft", "shop", "x", "--out", str(out), code=1)
    assert out.read_text(encoding="utf-8") == "keep me" and planner.assignments == []


# Reports


def run_all(app: Foreman, executor: ScriptedExecutor) -> None:
    asyncio.run(Scheduler(app._orchestrator, [executor]).run_until_idle())


def test_a_report_says_what_waits_for_you(planning_app: Foreman, repo: Path) -> None:
    load(
        planning_app,
        repo,
        task_spec("first", title="First"),
        task_spec("second", title="Second", depends_on=["first"]),
    )
    run_all(planning_app, ScriptedExecutor(summary="Changed  app.py"))
    report = planning_app.report()
    assert (report.done, len(report.tasks)) == (0, 2)
    first, second = report.tasks
    assert first.task.status is S.REVIEWING and "foreman task review" in first.needs_you
    assert second.task.status is S.PENDING and second.attempts == 0
    assert first.attempts == 1 and first.changed == ("app.py",)
    assert first.checks[0].state == "passed" and first.review == "none yet"
    assert first.summary == "Changed  app.py"
    assert "still needed" not in first.needs_you

    from foreman.cli.render import report as show

    text = show(report)
    assert "## Needs you" in text and "0 of 2 tasks done" in text
    assert "### 2. Second" in text and "NEXT:" in text
    assert "The agent said: Changed  app.py" in text


def test_a_blocked_task_and_flagged_changes_are_reported(planning_app: Foreman, repo: Path) -> None:
    from support import set_value

    def stray(assignment: Assignment) -> None:
        set_value(assignment.workspace, 2)
        (assignment.workspace / "extra.txt").write_text("x", encoding="utf-8")

    load(planning_app, repo, task_spec("only", title="Only"))
    run_all(planning_app, ScriptedExecutor(stray))
    report = planning_app.report(planning_app.boards()[0].objective.id)
    (item,) = report.tasks
    assert "extra.txt" in item.flagged
    from foreman.cli.render import report as show

    assert "FLAGGED" in show(report)


def test_there_is_nothing_to_report_before_any_objective(planning_app: Foreman) -> None:
    from foreman.domain.errors import NotFoundError

    with pytest.raises(NotFoundError, match="no objectives"):
        planning_app.report()


def test_drafting_before_allowing_an_engine_says_what_to_do(
    planning_app: Foreman, repo: Path
) -> None:
    project = planning_app.add_project(repo)
    planning_app._engines.fixed = (Planner([reply()]),)
    with pytest.raises(ConflictError, match=r"has not allowed an engine.*scripted"):
        asyncio.run(planning_app.draft_plan(project.name, "anything"))
    (draft,) = [t for b in planning_app.boards() for t in b.tasks]
    assert draft.status is S.CANCELLED
