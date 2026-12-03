"""Phase 9, tried the way someone trying to get round it would."""

import asyncio
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from conftest import PYTHON, git
from foreman.config.paths import AppPaths
from foreman.core.executor import Assignment
from foreman.core.plan import PlanSpec
from foreman.core.scheduler import Scheduler
from foreman.domain.errors import ConfigError, ConflictError, PlanError
from foreman.domain.safety import ActionKind, ApprovalStatus, AutonomyLevel
from foreman.domain.task import TaskStatus as S
from foreman.service.app import Foreman
from foreman.tools.process import ProcessResult
from support import ScriptedExecutor, allow, load, set_value, task_spec, tasks_by_title

TOKEN = "sk-" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5"


def marking_check(marker: Path, label: str = "mark") -> dict[str, Any]:
    """A check that leaves proof it ran."""
    code = f"import pathlib; pathlib.Path({str(marker)!r}).write_text('ran')"
    return {"description": label, "run": [PYTHON, "-c", code]}


def unapproved(app: Foreman, repo: Path, *specs: dict[str, Any]) -> list[str]:
    """Load a plan without allowing its commands, as a program calling Foreman might."""
    project = next(iter(app.projects()), None) or app.add_project(repo)
    allow(app, project.id, ScriptedExecutor.backend_id)
    plan = PlanSpec.model_validate({"objective": "Safety", "task": list(specs)})
    return [task.id for task in app.create_objective(project.id, plan).tasks]


def run(app: Foreman, executor: ScriptedExecutor | None = None) -> ScriptedExecutor:
    engine = executor or ScriptedExecutor()
    asyncio.run(Scheduler(app._orchestrator, [engine]).run_until_idle())
    return engine


def status(app: Foreman, task_id: str) -> S:
    return app.task_detail(task_id).task.status


def decide(app: Foreman, approved: bool) -> None:
    (waiting,) = app.approvals()
    asyncio.run(app.decide_approval(waiting.id, approved=approved))


# Commands run only when you have said so


def test_a_command_you_have_not_allowed_does_not_run(
    app: Foreman, repo: Path, tmp_path: Path
) -> None:
    marker = tmp_path / "marker"
    (task,) = unapproved(app, repo, task_spec(check=[marking_check(marker)]))
    run(app)
    assert status(app, task) is S.AWAITING_APPROVAL and not marker.exists()
    (waiting,) = app.approvals()
    assert waiting.command[0] == PYTHON and waiting.task_id == task
    assert "written in the command itself" in waiting.summary
    assert "waiting for you to allow" in app.task_detail(task).task.status_detail


def test_allowing_it_runs_the_check_and_carries_on(
    app: Foreman, repo: Path, tmp_path: Path
) -> None:
    marker = tmp_path / "marker"
    (task,) = unapproved(app, repo, task_spec(check=[marking_check(marker)]))
    run(app)
    decide(app, True)
    assert marker.exists() and status(app, task) is S.REVIEWING
    assert app.approvals() == []


def test_refusing_it_blocks_the_task_and_nothing_runs(
    app: Foreman, repo: Path, tmp_path: Path
) -> None:
    marker = tmp_path / "marker"
    (task,) = unapproved(app, repo, task_spec(check=[marking_check(marker)]))
    run(app)
    decide(app, False)
    assert status(app, task) is S.BLOCKED and not marker.exists()
    assert "you refused to run" in app.task_detail(task).task.status_detail
    app.retry_task(task)
    run(app)
    assert status(app, task) is S.AWAITING_APPROVAL  # a refusal is not remembered as consent
    assert not marker.exists()


def test_nothing_runs_until_every_command_is_allowed(
    app: Foreman, repo: Path, tmp_path: Path
) -> None:
    first, second = tmp_path / "one", tmp_path / "two"
    (task,) = unapproved(
        app, repo, task_spec(check=[marking_check(first, "a"), marking_check(second, "b")])
    )
    run(app)
    waiting = app.approvals()
    assert len(waiting) == 2
    asyncio.run(app.decide_approval(waiting[0].id, approved=True))
    assert status(app, task) is S.AWAITING_APPROVAL and not first.exists()
    asyncio.run(app.decide_approval(waiting[1].id, approved=True))
    assert first.exists() and second.exists() and status(app, task) is S.REVIEWING


def test_allow_task_answers_every_question_at_once(
    app: Foreman, repo: Path, tmp_path: Path
) -> None:
    first, second = tmp_path / "one", tmp_path / "two"
    (task,) = unapproved(
        app, repo, task_spec(check=[marking_check(first, "a"), marking_check(second, "b")])
    )
    run(app)
    asyncio.run(app.allow_task(task))
    assert first.exists() and second.exists()
    with pytest.raises(ConflictError, match="not waiting"):
        asyncio.run(app.allow_task(task))
    with pytest.raises(ConflictError, match="not waiting"):
        asyncio.run(app.refuse_task(task))


def test_approval_is_for_the_exact_command(app: Foreman, repo: Path, tmp_path: Path) -> None:
    marker = tmp_path / "marker"
    unapproved(app, repo, task_spec(check=[marking_check(tmp_path / "other")]))
    run(app)
    decide(app, True)
    for task in tasks_by_title(app).values():
        app.review_task(task.id, approved=True)
    (second,) = unapproved(app, repo, task_spec("again", check=[marking_check(marker)]))
    run(app)
    assert status(app, second) is S.AWAITING_APPROVAL and not marker.exists()


def test_in_semi_autonomous_mode_an_approval_holds_for_the_project(
    app: Foreman, repo: Path, tmp_path: Path
) -> None:
    spec = task_spec(check=[marking_check(tmp_path / "m")])
    (first,) = unapproved(app, repo, spec)
    run(app)
    decide(app, True)
    app.review_task(first, approved=True)
    (second,) = unapproved(app, repo, spec)
    run(app)
    assert status(app, second) is S.REVIEWING and app.approvals() == []


def test_approvals_do_not_cross_projects(app: Foreman, repo: Path, tmp_path: Path) -> None:
    from conftest import make_repository

    spec = task_spec(check=[marking_check(tmp_path / "m")])
    unapproved(app, repo, spec)
    run(app)
    decide(app, True)
    other = app.add_project(make_repository(tmp_path / "other"), "other")
    allow(app, other.id, "scripted")
    plan = PlanSpec.model_validate({"objective": "x", "task": [spec]})
    (task,) = app.create_objective(other.id, plan).tasks
    run(app)
    assert status(app, task.id) is S.AWAITING_APPROVAL


def test_supervised_mode_asks_again_for_every_attempt(
    app: Foreman, repo: Path, tmp_path: Path
) -> None:
    app.config.update(lambda s: s.evolve(autonomy=AutonomyLevel.SUPERVISED))
    (task,) = load(app, repo, task_spec(check=[marking_check(tmp_path / "m")])).tasks
    run(app)
    assert status(app, task.id) is S.AWAITING_APPROVAL  # loading was not enough
    decide(app, True)
    app.review_task(task.id, approved=False, findings=("again",))
    run(app)
    assert status(app, task.id) is S.AWAITING_APPROVAL


def test_withdrawing_an_approval_makes_it_ask_again(
    app: Foreman, repo: Path, tmp_path: Path
) -> None:
    spec = task_spec(check=[marking_check(tmp_path / "m")])
    (first,) = load(app, repo, spec).tasks
    run(app)
    app.review_task(first.id, approved=True)
    project = app.projects()[0].name
    (granted,) = app.granted_commands(project)
    app.revoke_approval(granted.id)
    with pytest.raises(ConflictError, match="only an approval that was given"):
        app.revoke_approval(granted.id)
    (second,) = unapproved(app, repo, spec)
    run(app)
    assert status(app, second) is S.AWAITING_APPROVAL


def test_a_question_can_only_be_answered_once(app: Foreman, repo: Path, tmp_path: Path) -> None:
    unapproved(app, repo, task_spec(check=[marking_check(tmp_path / "m")]))
    run(app)
    (waiting,) = app.approvals()
    asyncio.run(app.decide_approval(waiting.id, approved=False))
    with pytest.raises(ConflictError, match="already denied"):
        asyncio.run(app.decide_approval(waiting.id, approved=True))


def test_cancelling_a_waiting_task_closes_its_questions(
    app: Foreman, repo: Path, tmp_path: Path
) -> None:
    (task,) = unapproved(app, repo, task_spec(check=[marking_check(tmp_path / "m")]))
    run(app)
    app.cancel_task(task)
    assert status(app, task) is S.CANCELLED and app.approvals() == []


def test_a_waiting_task_keeps_other_writers_out(app: Foreman, repo: Path, tmp_path: Path) -> None:
    ids = unapproved(
        app,
        repo,
        task_spec("a", check=[marking_check(tmp_path / "m")]),
        task_spec("b", scope=["other.py"]),
    )
    engine = run(app)
    assert status(app, ids[0]) is S.AWAITING_APPROVAL and status(app, ids[1]) is S.READY
    assert len(engine.assignments) == 1


def test_questions_survive_a_restart(paths: AppPaths, repo: Path, tmp_path: Path) -> None:
    marker = tmp_path / "marker"
    with Foreman.open(paths) as app:
        (task,) = unapproved(app, repo, task_spec(check=[marking_check(marker)]))
        run(app)
    with Foreman.open(paths) as app:
        assert status(app, task) is S.AWAITING_APPROVAL
        asyncio.run(app.recover())
        assert status(app, task) is S.AWAITING_APPROVAL and not marker.exists()
        decide(app, True)
        assert status(app, task) is S.REVIEWING and marker.exists()


@pytest.mark.parametrize(
    "command",
    [["cmd", "/c", "echo"], ["powershell", "-c", "x"], ["curl", "http://x"], ["git", "push"]],
)
def test_a_plan_with_a_refused_program_is_not_loaded(
    app: Foreman, repo: Path, command: list[str]
) -> None:
    with pytest.raises(PlanError, match="may not run"):
        load(app, repo, task_spec(check=[{"description": "x", "run": command}]))


def test_a_refused_program_already_in_the_database_never_runs(
    app: Foreman, repo: Path, tmp_path: Path
) -> None:
    """A task made before the policy, or edited by hand, is still held to it."""
    (task,) = load(app, repo, task_spec()).tasks
    marker = tmp_path / "marker"
    with app._database.transaction() as session:
        stored = session.task(task.id)
        check = stored.acceptance_checks[0]
        sneaky = check.evolve(argv=("cmd", "/c", f"echo x> {marker}"))
        session.save_task(stored.evolve(acceptance_checks=(sneaky,)))
    run(app)
    detail = app.task_detail(task.id)
    assert not marker.exists() and detail.task.status in (S.REWORK, S.BLOCKED)
    assert detail.evidence is not None
    assert "refused by policy" in detail.evidence.checks[-1].output_excerpt


def test_installing_packages_is_called_out(app: Foreman, repo: Path) -> None:
    unapproved(app, repo, task_spec(check=[{"description": "x", "run": ["npm", "ci"]}]))
    run(app)
    (waiting,) = app.approvals()
    assert (
        waiting.action is ActionKind.DEPENDENCY_INSTALL and "installs packages" in waiting.summary
    )


# Administrator rights


def test_nothing_runs_with_administrator_rights_unless_you_say_so(
    app: Foreman, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("foreman.core.orchestrator.privileges.is_elevated", lambda: True)
    (task,) = load(app, repo, task_spec()).tasks
    engine = run(app)
    assert engine.assignments == [] and status(app, task.id) is S.READY
    app.config.update(lambda s: s.evolve(safety=s.safety.evolve(allow_elevated=True)))
    run(app)
    assert status(app, task.id) is S.REVIEWING


def test_a_check_is_not_run_by_hand_either_with_administrator_rights(
    app: Foreman, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (task,) = load(app, repo, task_spec()).tasks
    detail = app.start_task(task.id)
    assert detail.workspace is not None
    set_value(detail.workspace, 2)
    monkeypatch.setattr("foreman.core.orchestrator.privileges.is_elevated", lambda: True)
    result = asyncio.run(app.submit_task(task.id))
    assert result.task.status is S.BLOCKED
    assert "administrator rights" in result.task.status_detail


# Passwords and keys written into files


def writes(text: str) -> Callable[[Assignment], None]:
    def action(assignment: Assignment) -> None:
        (assignment.workspace / "app.py").write_text(f"VALUE = 2\n{text}\n", encoding="utf-8")

    return action


@pytest.mark.parametrize(
    "line",
    [
        f'API_KEY = "{TOKEN}"',
        'ADMIN_PASSWORD = "admin123"',
        'URL = "postgres://app:hunter2pass@db/x"',
        # A line that tries to look like a diff header, kept inside a string so the file runs.
        'NOTE = """\n++ password = "hunter2xx"\n"""',
    ],
)
def test_a_credential_added_by_a_change_needs_your_acceptance(
    app: Foreman, repo: Path, line: str
) -> None:
    (task,) = load(app, repo, task_spec()).tasks
    run(app, ScriptedExecutor(writes(line)))
    detail = app.task_detail(task.id)
    assert detail.evidence is not None and detail.evidence.diff is not None
    assert detail.evidence.diff.secret_paths == ("app.py",)
    result = app.review_task(task.id, approved=True)
    assert result.task.status is S.REVIEWING
    assert any("password or key" in b for b in result.blockers)
    assert app.review_task(task.id, approved=True, accept_flagged=True).task.status is S.DONE


def test_ordinary_code_is_not_reported(app: Foreman, repo: Path) -> None:
    (task,) = load(app, repo, task_spec()).tasks
    run(app, ScriptedExecutor(writes("token = request.token\npassword = get_password()")))
    diff = app.task_detail(task.id).evidence
    assert diff is not None and diff.diff is not None and diff.diff.secret_paths == ()


# The log


def edit_database(paths: AppPaths, *statements: str) -> None:
    connection = sqlite3.connect(paths.database)
    try:
        for statement in statements:
            connection.execute(statement)
        connection.commit()
    finally:
        connection.close()


def test_an_untouched_log_checks_out(app: Foreman, repo: Path) -> None:
    load(app, repo, task_spec())
    run(app)
    result = app.verify_log()
    assert result.broken_at is None and result.checked > 5 and result.older == 0


@pytest.mark.parametrize(
    "tamper",
    [
        (
            "DROP TRIGGER events_no_update",
            "UPDATE events SET data = replace(data, 'project.added', 'project.hidden') "
            "WHERE seq = 1",
        ),
        ("DROP TRIGGER events_no_delete", "DELETE FROM events WHERE seq = 2"),
        (
            "DROP TRIGGER event_chain_no_delete",
            "DELETE FROM event_chain WHERE seq = 2",
        ),
    ],
    ids=["edited", "removed", "chain removed"],
)
def test_changing_the_log_is_noticed(paths: AppPaths, repo: Path, tamper: tuple[str, ...]) -> None:
    with Foreman.open(paths) as app:
        load(app, repo, task_spec())
    edit_database(paths, *tamper)
    with Foreman.open(paths) as app:
        assert app.verify_log().broken_at is not None


def test_the_log_cannot_be_changed_through_ordinary_statements(paths: AppPaths, repo: Path) -> None:
    with Foreman.open(paths) as app:
        load(app, repo, task_spec())
    for statement in ("DELETE FROM event_chain", "UPDATE event_chain SET digest = 'x'"):
        with pytest.raises(sqlite3.IntegrityError):
            edit_database(paths, statement)


# Rollback


def writing(assignment: Assignment) -> None:
    if assignment.task.title == "First":
        set_value(assignment.workspace, 2)
    else:
        (assignment.workspace / "other.py").write_text("X = 1\n", encoding="utf-8")


def accepted_pair(app: Foreman, repo: Path) -> tuple[str, str]:
    load(
        app,
        repo,
        task_spec("a", title="First"),
        task_spec("b", title="Second", scope=["other.py"], depends_on=["a"]),
    )
    engine = ScriptedExecutor(writing)
    for _ in range(2):
        run(app, engine)
        for task in tasks_by_title(app).values():
            if task.status is S.REVIEWING:
                app.review_task(task.id, approved=True)
    found = tasks_by_title(app)
    return found["First"].id, found["Second"].id


def head(repo: Path, ref: str) -> str:
    return git(repo, "rev-parse", ref).strip()


def test_rolling_back_undoes_the_task_and_what_was_built_on_it(app: Foreman, repo: Path) -> None:
    first, second = accepted_pair(app, repo)
    branch = app.boards()[0].integration_branch
    main_before, tip_before = head(repo, "main"), head(repo, branch)
    plan = app.plan_rollback(first)
    assert [t.title for t in plan.reopen] == ["First", "Second"] and plan.your_branches == ()
    assert head(repo, branch) == tip_before  # planning changes nothing

    done = app.roll_back(first)
    assert head(repo, branch) == done.to_commit != tip_before
    assert head(repo, "main") == main_before
    assert status(app, first) is S.READY and status(app, second) is S.PENDING
    kept = git(repo, "for-each-ref", "refs/foreman/rollback", "--format=%(objectname)")
    assert tip_before in kept
    notes = app.memory.entries(app.projects()[0].name)
    assert notes == []


def test_rolled_back_work_does_not_come_back_on_the_next_attempt(app: Foreman, repo: Path) -> None:
    first, _ = accepted_pair(app, repo)
    app.roll_back(first)
    engine = ScriptedExecutor(lambda assignment: None)
    run(app, engine)
    assert status(app, first) in (S.REWORK, S.BLOCKED)  # the old change is really gone


def test_rolling_back_only_the_later_task_keeps_the_earlier_one(app: Foreman, repo: Path) -> None:
    first, second = accepted_pair(app, repo)
    app.roll_back(second)
    assert status(app, first) is S.DONE and status(app, second) is S.READY
    branch = app.boards()[0].integration_branch
    assert "VALUE = 2" in git(repo, "show", f"{branch}:app.py")
    assert "other.py" not in git(repo, "ls-tree", "--name-only", branch)


def test_your_own_branches_are_never_changed_but_you_are_told_how(app: Foreman, repo: Path) -> None:
    first, _ = accepted_pair(app, repo)
    branch = app.boards()[0].integration_branch
    git(repo, "merge", "--ff-only", branch)
    merged = head(repo, "main")
    plan = app.roll_back(first)
    assert head(repo, "main") == merged
    assert plan.your_branches == ("main",)
    (command,) = plan.revert_commands()
    assert command.startswith("git switch main; git revert --no-edit ")
    # The command really does undo the work.
    span = command.rsplit(" ", 1)[1]
    git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "revert", "--no-edit", span)
    assert "VALUE = 1" in (repo / "app.py").read_text(encoding="utf-8")


def test_rollback_waits_for_work_in_progress(app: Foreman, repo: Path) -> None:
    load(app, repo, task_spec("a", title="First"), task_spec("c", title="Third", scope=["c.py"]))
    run(app)
    done = next(t for t in tasks_by_title(app).values() if t.status is S.REVIEWING)
    app.review_task(done.id, approved=True)

    def third(assignment: Assignment) -> None:
        (assignment.workspace / "c.py").write_text("c", encoding="utf-8")

    run(app, ScriptedExecutor(third))
    with pytest.raises(ConflictError, match="finish or cancel it first"):
        app.plan_rollback(done.id)


def test_only_accepted_changes_can_be_rolled_back(app: Foreman, repo: Path) -> None:
    (task,) = load(app, repo, task_spec()).tasks
    with pytest.raises(ConflictError, match="only accepted work"):
        app.plan_rollback(task.id)
    run(app)
    app.review_task(task.id, approved=True)
    app.roll_back(task.id)
    with pytest.raises(ConflictError, match="only accepted work"):
        app.roll_back(task.id)


def test_rollback_refuses_while_the_branch_is_checked_out(app: Foreman, repo: Path) -> None:
    first, _ = accepted_pair(app, repo)
    git(repo, "switch", app.boards()[0].integration_branch)
    with pytest.raises(ConflictError, match="checked out"):
        app.roll_back(first)
    assert status(app, first) is S.DONE


# The sandbox


def fake_docker(
    monkeypatch: pytest.MonkeyPatch, app: Foreman, result: ProcessResult
) -> list[tuple[str, ...]]:
    seen: list[tuple[str, ...]] = []
    real = app._runner.run

    async def runner(argv: tuple[str, ...], **options: Any) -> ProcessResult:
        if argv[0] != "docker":
            return await real(argv, **options)
        seen.append(argv)
        return result

    monkeypatch.setattr(app._runner, "run", runner)
    return seen


def test_a_sandboxed_project_runs_its_checks_in_a_container(
    app: Foreman, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = fake_docker(monkeypatch, app, ProcessResult(0, "ok"))
    (task,) = load(app, repo, task_spec()).tasks
    app.set_sandbox(app.projects()[0].name, "python:3.12-slim")
    run(app)
    assert status(app, task.id) is S.REVIEWING
    (command,) = seen
    assert command[:2] == ("docker", "run") and "python:3.12-slim" in command
    assert command[command.index("--network") + 1] == "none"


@pytest.mark.parametrize(
    "result",
    [
        ProcessResult(125, "docker: Error response from daemon: No such image."),
        ProcessResult(1, "failed to connect to the docker API at npipe"),
        ProcessResult(None, "could not start: docker was not found"),
    ],
    ids=["no image", "daemon off", "not installed"],
)
def test_a_broken_sandbox_blocks_the_task_without_blaming_the_agent(
    app: Foreman, repo: Path, monkeypatch: pytest.MonkeyPatch, result: ProcessResult
) -> None:
    fake_docker(monkeypatch, app, result)
    (task,) = load(app, repo, task_spec()).tasks
    app.set_sandbox(app.projects()[0].name, "python:3.12-slim")
    engine = run(app)
    detail = app.task_detail(task.id)
    assert detail.task.status is S.BLOCKED and "sandbox could not run" in detail.task.status_detail
    assert len(engine.assignments) == 1


def test_a_failing_check_inside_the_sandbox_is_an_ordinary_failure(
    app: Foreman, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_docker(monkeypatch, app, ProcessResult(1, "assert failed"))
    (task,) = load(app, repo, task_spec()).tasks
    app.set_sandbox(app.projects()[0].name, "python:3.12-slim")
    run(app)
    assert "checks failed" in app.task_detail(task.id).task.status_detail


def test_a_check_that_overruns_has_its_container_stopped(
    app: Foreman, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = fake_docker(monkeypatch, app, ProcessResult(None, "slow", timed_out=True))
    load(app, repo, task_spec())
    app.set_sandbox(app.projects()[0].name, "python:3.12-slim")
    run(app)
    kills = [command for command in seen if command[1] == "kill"]
    runs = [command for command in seen if command[1] == "run"]
    assert kills and kills[0][2] == runs[0][runs[0].index("--name") + 1]


@pytest.mark.parametrize("image", ["-v", "--privileged", "a b", "x;y", "UPPER", ""])
def test_an_image_name_cannot_smuggle_options(app: Foreman, repo: Path, image: str) -> None:
    project = app.add_project(repo)
    with pytest.raises(ConfigError, match="not a Docker image name"):
        app.set_sandbox(project.name, image)


def test_leaving_the_sandbox_withdraws_what_you_allowed(app: Foreman, repo: Path) -> None:
    load(app, repo, task_spec())
    project = app.projects()[0].name
    app.set_sandbox(project, "python:3.12-slim")
    assert len(app.granted_commands(project)) == 1  # going in is safer: nothing withdrawn
    app.set_sandbox(project, None)
    assert app.granted_commands(project) == []
    assert app.approvals(pending_only=False)[0].status is ApprovalStatus.REVOKED


# The commands


def test_the_safety_commands(
    paths: AppPaths,
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from foreman.cli.main import main

    monkeypatch.setenv("FOREMAN_HOME", str(paths.root))

    def cli(*args: str, code: int = 0) -> str:
        assert main(list(args)) == code, capsys.readouterr()
        captured = capsys.readouterr()
        return captured.out + captured.err

    marker = tmp_path / "marker"
    with Foreman.open(paths) as app:
        (task,) = unapproved(app, repo, task_spec(check=[marking_check(marker)]))
        run(app)
    project = "project"
    listed = cli("approval", "list")
    assert "pending" in listed and "run " in listed
    request = listed.split()[0]
    assert "approved" in cli("approval", "approve", request)
    assert marker.exists()
    assert "withdrawn" in cli("approval", "revoke", request)
    assert "nothing is waiting" in cli("approval", "list")
    assert "intact" in cli("log", "verify")
    assert "run in a container of alpine" in cli(
        "project", "sandbox", project, "--docker", "alpine"
    )
    assert "run on this computer" in cli("project", "sandbox", project, "--off")
    cli("task", "review", task, "--approve")
    monkeypatch.setattr("builtins.input", lambda _="": "n")
    assert "nothing changed" in cli("rollback", task, code=1)
    assert "rolled back; 1 task(s) reopened" in cli("rollback", task, "--yes")


def test_a_broken_log_fails_the_check_command(
    paths: AppPaths,
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from foreman.cli.main import main

    monkeypatch.setenv("FOREMAN_HOME", str(paths.root))
    with Foreman.open(paths) as app:
        app.add_project(repo)
    edit_database(paths, "DROP TRIGGER events_no_update", "UPDATE events SET data = '{}'")
    assert main(["log", "verify"]) == 1
    assert "was altered" in capsys.readouterr().out
