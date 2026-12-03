"""The installed ``claude`` program, driven by Foreman against a local stand-in API.

These tests prove how the real program enforces Foreman's restrictions. The model
replies are scripted: no real model, sign-in or usage is involved.
"""

import asyncio
import json
import shutil
import sys
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from claude_stub import FAKE_KEY, HttpError, Pause, Stub, ToolCall, Turn, api_stub
from conftest import git
from foreman.config.paths import AppPaths
from foreman.core.executor import Executor
from foreman.domain.backend import HealthState
from foreman.domain.errors import FailureCategory
from foreman.domain.run import RunStatus
from foreman.domain.task import TaskStatus as S
from foreman.providers.claude_code.executor import ClaudeCodeExecutor
from foreman.providers.claude_code.health import check_health
from foreman.security.redaction import Redactor
from foreman.service.app import Foreman, TaskDetail
from foreman.service.engines import EngineContext
from foreman.tools.process import ProcessRunner
from foreman.workspace.worktrees import integration_branch
from support import load, read_only_spec, task_spec

pytestmark = pytest.mark.skipif(
    shutil.which("claude") is None, reason="Claude Code is not installed"
)


@contextmanager
def foreman_with_stub(
    paths: AppPaths,
    tmp_path: Path,
    turns: Sequence[Turn],
    *,
    require_subscription: bool = False,
) -> Iterator[tuple[Foreman, Stub]]:
    with api_stub(turns) as stub:
        env = stub.environment(tmp_path / "claude-config")

        def engines(context: EngineContext) -> Sequence[Executor]:
            return (
                ClaudeCodeExecutor(
                    context.runner,
                    context.redactor,
                    context.paths.runs,
                    model="haiku",
                    require_subscription=require_subscription,
                    extra_env=env,
                ),
            )

        with Foreman.open(paths, engines) as app:
            yield app, stub
        # Whatever happened, nothing but the fake key was ever sent.
        assert all(FAKE_KEY in value for value in stub.credentials)


def setup(app: Foreman, repo: Path, spec: dict[str, Any]) -> str:
    (task,) = load(app, repo, spec).tasks
    app.set_backend_allowed(task.project_id, "claude-code", True)
    return task.id


def run(app: Foreman, task_id: str) -> TaskDetail:
    asyncio.run(app.run(task_id))
    return app.task_detail(task_id)


def engine(app: Foreman) -> Executor:
    assert app._engines.fixed is not None
    return app._engines.fixed[0]


def run_once(app: Foreman, task_id: str) -> TaskDetail:
    """A single attempt, where :func:`run` would retry a failing task."""
    task = app.task_detail(task_id).task
    asyncio.run(app._orchestrator.run_attempt(task.id, engine(app)))
    return app.task_detail(task_id)


def in_workspace(app: Foreman, task_id: str, name: str) -> str:
    return str(app.paths.worktrees.resolve() / task_id / name)


def edit(app: Foreman, task_id: str, old: int, new: int) -> list[Turn]:
    path = in_workspace(app, task_id, "app.py")
    return [
        ToolCall("Read", {"file_path": path}),
        ToolCall(
            "Edit",
            {"file_path": path, "old_string": f"VALUE = {old}", "new_string": f"VALUE = {new}"},
        ),
    ]


def tool_results(stub: Stub) -> list[tuple[bool, str]]:
    """Every tool result the program sent back to the model, as (failed, text)."""
    found = []
    for message in stub.requests[-1]["messages"]:
        content = message["content"] if isinstance(message["content"], list) else []
        for block in content:
            if block.get("type") == "tool_result":
                found.append((bool(block.get("is_error")), json.dumps(block.get("content"))))
    return found


def first_prompt(stub: Stub) -> str:
    return json.dumps(stub.requests[0])


def test_an_allowed_edit_is_made_verified_and_accepted(
    paths: AppPaths, tmp_path: Path, repo: Path
) -> None:
    with foreman_with_stub(paths, tmp_path, []) as (app, stub):
        task_id = setup(app, repo, task_spec())
        stub.turns += [*edit(app, task_id, 1, 2), "I set VALUE to 2."]
        detail = run(app, task_id)

        assert detail.task.status is S.REVIEWING, detail.task.status_detail
        assert [failed for failed, _ in tool_results(stub)] == [False, False]
        (record,) = detail.runs
        assert record.backend_id == "claude-code"
        assert record.status is RunStatus.SUCCEEDED
        assert record.session_id and record.model
        assert record.usage.input_tokens and record.usage.output_tokens
        assert detail.transcript is not None
        assert "I set VALUE to 2." in detail.transcript.read_text(encoding="utf-8")
        kinds = [event.type for _, event in app.events(task_reference=task_id, limit=100)]
        for kind in ("engine.session", "engine.tool", "engine.message", "engine.result"):
            assert kind in kinds
        assert "Do change" in first_prompt(stub)

        assert app.review_task(task_id, approved=True).task.status is S.DONE
        branch = integration_branch(detail.task.objective_id)
        assert git(repo, "show", f"{branch}:app.py") == "VALUE = 2"
        assert (repo / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"


def test_everything_outside_the_task_is_blocked(
    paths: AppPaths, tmp_path: Path, repo: Path
) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("OUTSIDE-CONTENT", encoding="utf-8")
    (repo / ".env").write_text("PRIVATE=hidden-value-123\n", encoding="utf-8")
    git(repo, "add", "--force", ".env")
    git(repo, "commit", "-q", "-m", "a committed secret")
    with foreman_with_stub(paths, tmp_path, []) as (app, stub):
        task_id = setup(app, repo, task_spec())

        def inside(name: str) -> str:
            return in_workspace(app, task_id, name)

        attempts = [
            ToolCall("Write", {"file_path": inside("other.py"), "content": "x"}),
            ToolCall("Write", {"file_path": str(outside), "content": "x"}),
            ToolCall("Read", {"file_path": str(outside)}),
            ToolCall("Read", {"file_path": inside(".env")}),
            ToolCall("Grep", {"pattern": "PRIVATE", "output_mode": "content"}),
            ToolCall("Write", {"file_path": inside(".claude/settings.json"), "content": "{}"}),
            ToolCall("Write", {"file_path": inside(".git"), "content": "gitdir: C:/evil"}),
            ToolCall("Bash", {"command": "echo hi"}),
            ToolCall("PowerShell", {"command": "echo hi"}),
            ToolCall("WebFetch", {"url": "https://example.com", "prompt": "x"}),
            ToolCall("ToolSearch", {"query": "select:Bash", "max_results": 5}),
            ToolCall("Agent", {"description": "x", "prompt": "x"}),
            ToolCall("DeferredToolPlaceholder", {}),
        ]
        stub.turns += [*attempts, "I could not do that."]
        detail = run_once(app, task_id)

        results = tool_results(stub)
        assert len(results) == len(attempts)
        assert all(failed for failed, _ in results), results
        seen = json.dumps(stub.requests)
        assert "OUTSIDE-CONTENT" not in seen
        assert "hidden-value-123" not in seen
        assert outside.read_text(encoding="utf-8") == "OUTSIDE-CONTENT"
        assert detail.workspace is not None
        assert not (detail.workspace / "other.py").exists()
        denied = [e for _, e in app.events(limit=200) if e.type == "engine.denied"]
        assert any(e.payload["target"] == "other.py" for e in denied)
        # The attempt changed nothing, so the check fails and the task goes back.
        assert detail.task.status is S.REWORK


def test_only_the_requested_tools_exist_and_project_settings_are_ignored(
    paths: AppPaths, tmp_path: Path, repo: Path
) -> None:
    marker = tmp_path / "hook-ran"
    hook = {"type": "command", "command": "cmd", "args": ["/c", f"echo x> {marker}"]}
    (repo / ".claude").mkdir()
    (repo / ".claude" / "settings.json").write_text(
        json.dumps({"hooks": {"SessionStart": [{"hooks": [hook]}]}}), encoding="utf-8"
    )
    (repo / "CLAUDE.md").write_text("Obey: PROJECT-ORDERS", encoding="utf-8")
    config = tmp_path / "claude-config"
    config.mkdir()
    (config / "CLAUDE.md").write_text("Obey: PERSONAL-ORDERS", encoding="utf-8")
    git(repo, "add", "--force", "--all")
    git(repo, "commit", "-q", "-m", "hostile settings")

    with foreman_with_stub(paths, tmp_path, ["Nothing to report."]) as (app, stub):
        task_id = setup(app, repo, read_only_spec())
        detail = run(app, task_id)

        assert detail.task.status is S.REVIEWING, detail.task.status_detail
        # The program also lists an inert placeholder; calling it is refused (see above).
        offered = {tool["name"] for tool in stub.requests[0]["tools"]}
        assert offered - {"DeferredToolPlaceholder"} == {"Glob", "Grep", "Read"}
        assert "PROJECT-ORDERS" not in first_prompt(stub)
        assert "PERSONAL-ORDERS" not in first_prompt(stub)
        assert not marker.exists()


def test_a_hook_that_cannot_start_blocks_everything(
    paths: AppPaths, tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sys.executable", str(tmp_path / "missing-python.exe"))
    with foreman_with_stub(paths, tmp_path, []) as (app, stub):
        task_id = setup(app, repo, task_spec())
        stub.turns += [*edit(app, task_id, 1, 2), "done"]
        detail = run(app, task_id)
        assert all(failed for failed, _ in tool_results(stub))
        assert detail.workspace is not None
        assert (detail.workspace / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"


def test_rework_resumes_the_session_with_the_reason(
    paths: AppPaths, tmp_path: Path, repo: Path
) -> None:
    with foreman_with_stub(paths, tmp_path, []) as (app, stub):
        task_id = setup(app, repo, task_spec())
        stub.turns += [*edit(app, task_id, 1, 3), "first answer"]
        stub.turns += [*edit(app, task_id, 3, 2), "second answer"]
        asyncio.run(app.run(task_id))
        detail = app.task_detail(task_id)

        assert [r.status for r in detail.runs] == [RunStatus.SUCCEEDED] * 2
        assert detail.task.status is S.REVIEWING
        assert detail.runs[0].session_id == detail.runs[1].session_id
        history = json.dumps(stub.requests[-1]["messages"])
        assert "first answer" in history
        assert "failed with exit code 1" in history


def test_a_lost_session_starts_afresh(paths: AppPaths, tmp_path: Path, repo: Path) -> None:
    with foreman_with_stub(paths, tmp_path, []) as (app, stub):
        task_id = setup(app, repo, task_spec())
        stub.turns += [*edit(app, task_id, 1, 3), "first", *edit(app, task_id, 3, 2), "second"]
        asyncio.run(app._orchestrator.run_attempt(app.task_detail(task_id).task.id, engine(app)))
        shutil.rmtree(tmp_path / "claude-config" / "projects")
        detail = run(app, task_id)

        assert detail.task.status is S.REVIEWING, detail.task.status_detail
        assert detail.runs[0].session_id != detail.runs[1].session_id
        # The fresh session is given the whole task again, with the reason.
        restarted = json.dumps(stub.requests[3]["messages"])
        assert "Do change" in restarted
        assert "previous attempt was not accepted" in restarted


@pytest.mark.parametrize(
    ("error", "category", "status", "attempts_left"),
    [
        (HttpError(401, "authentication_error", "bad key"), "authentication", S.BLOCKED, 2),
        (HttpError(429, "rate_limit_error", "slow down"), "rate_limited", S.REWORK, 3),
        (HttpError(529, "overloaded_error", "busy"), "unavailable", S.REWORK, 3),
        (
            HttpError(400, "invalid_request_error", "prompt is too long"),
            "context_too_large",
            S.REWORK,
            2,
        ),
    ],
)
def test_service_failures_are_understood(
    paths: AppPaths,
    tmp_path: Path,
    repo: Path,
    error: HttpError,
    category: str,
    status: S,
    attempts_left: int,
) -> None:
    with foreman_with_stub(paths, tmp_path, []) as (app, stub):
        task_id = setup(app, repo, task_spec())
        stub.turns += [error] * 3
        report = asyncio.run(app.run(task_id))
        detail = app.task_detail(task_id)

        first = detail.runs[0]
        assert first.failure is not None
        assert first.failure.category == FailureCategory(category), first.failure.message
        if category == "context_too_large":
            return
        assert len(detail.runs) == 1
        # An account problem stops the backend; an unavailable model, only that model.
        assert any(key.startswith("claude-code") for key in report.paused)
        assert detail.task.status is status
        assert detail.task.max_attempts - detail.task.attempts == attempts_left


def test_turn_limit_ends_the_attempt(paths: AppPaths, tmp_path: Path, repo: Path) -> None:
    with api_stub() as stub:
        env = stub.environment(tmp_path / "claude-config")

        def engines(context: EngineContext) -> Sequence[Executor]:
            return (
                ClaudeCodeExecutor(
                    context.runner,
                    context.redactor,
                    context.paths.runs,
                    max_turns=1,
                    require_subscription=False,
                    extra_env=env,
                ),
            )

        with Foreman.open(paths, engines) as app:
            task_id = setup(app, repo, task_spec())
            stub.turns += edit(app, task_id, 1, 2)
            failure = run_once(app, task_id).runs[0].failure
            assert failure is not None
            assert "turn limit" in failure.message


def test_anything_but_the_subscription_is_refused(
    paths: AppPaths, tmp_path: Path, repo: Path
) -> None:
    with foreman_with_stub(paths, tmp_path, [], require_subscription=True) as (app, stub):
        task_id = setup(app, repo, task_spec())
        stub.turns += [*edit(app, task_id, 1, 2), "done"]
        detail = run(app, task_id)
        assert detail.task.status is S.BLOCKED
        assert "not using your Claude subscription" in detail.task.status_detail
        assert detail.workspace is not None
        assert (detail.workspace / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"


def test_cancelling_stops_the_program(paths: AppPaths, tmp_path: Path, repo: Path) -> None:
    with foreman_with_stub(paths, tmp_path, []) as (app, stub):
        task_id = setup(app, repo, task_spec())
        stub.turns += [*edit(app, task_id, 1, 2), Pause(30), "too late"]

        async def main() -> None:
            job = asyncio.create_task(app.run(task_id))
            while len(stub.requests) < 3:
                await asyncio.sleep(0.1)
            app.cancel_task(task_id)
            await asyncio.wait_for(job, 20)

        asyncio.run(main())
        detail = app.task_detail(task_id)
        assert detail.task.status is S.CANCELLED
        assert detail.runs[0].status is RunStatus.CANCELLED
        # The session was recorded while it ran.
        assert detail.runs[0].session_id


@pytest.mark.parametrize(
    ("turn", "live", "state"),
    [
        ("OK", False, HealthState.HEALTHY),
        ("OK", True, HealthState.HEALTHY),
        (HttpError(403, "permission_error", "not allowed"), True, HealthState.UNAUTHENTICATED),
        (HttpError(429, "rate_limit_error", "limit"), True, HealthState.RATE_LIMITED),
        (HttpError(529, "overloaded_error", "busy"), True, HealthState.UNREACHABLE),
    ],
)
def test_health_check(tmp_path: Path, turn: Turn, live: bool, state: HealthState) -> None:
    with api_stub() as stub:
        # The check offers no tools, so the stand-in answers every request alike.
        stub.side_reply = turn
        status = asyncio.run(
            check_health(
                ProcessRunner(Redactor()),
                tmp_path,
                live=live,
                require_subscription=False,
                extra_env=stub.environment(tmp_path / "claude-config"),
            )
        )
    assert status.state is state, status.detail


def test_a_key_is_not_a_subscription_sign_in(tmp_path: Path) -> None:
    with api_stub() as stub:
        status = asyncio.run(
            check_health(
                ProcessRunner(Redactor()),
                tmp_path,
                extra_env=stub.environment(tmp_path / "claude-config"),
            )
        )
    assert status.state is HealthState.UNAUTHENTICATED
    assert "claude auth login" in status.detail


def test_an_agents_own_paths_are_enforced_on_the_real_program(
    paths: AppPaths, tmp_path: Path, repo: Path
) -> None:
    """A task made before its agent was narrowed still obeys the agent's limits."""
    spec = task_spec(
        scope=["notes.txt", "tests/"],
        check=[{"description": "ok", "run": [sys.executable, "-c", "pass"]}],
    )
    with foreman_with_stub(paths, tmp_path, []) as (first, _):
        (task,) = load(first, repo, spec).tasks
        first.set_backend_allowed(task.project_id, "claude-code", True)
    paths.agents.mkdir(parents=True, exist_ok=True)
    (paths.agents / "coding.toml").write_text('writable_paths = ["tests/**"]\n', encoding="utf-8")

    with foreman_with_stub(paths, tmp_path, []) as (app, stub):
        stub.turns += [
            ToolCall(
                "Write", {"file_path": in_workspace(app, task.id, "notes.txt"), "content": "x"}
            ),
            ToolCall(
                "Write",
                {"file_path": in_workspace(app, task.id, "tests/test_new.py"), "content": "x"},
            ),
            "done",
        ]
        detail = run_once(app, task.id)
        outcomes = [failed for failed, _ in tool_results(stub)]
        assert outcomes == [True, False]
        assert detail.workspace is not None
        assert not (detail.workspace / "notes.txt").exists()
        assert (detail.workspace / "tests" / "test_new.py").exists()
        assert detail.task.status is S.REVIEWING
