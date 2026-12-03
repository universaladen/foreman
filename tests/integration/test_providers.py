"""Model providers doing real tasks in real repositories, with scripted replies."""

import asyncio
import json
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from conftest import git
from foreman.config.paths import AppPaths
from foreman.domain.errors import ConflictError, NotFoundError
from foreman.domain.run import RunStatus
from foreman.domain.task import TaskStatus as S
from foreman.runtime.executor import fit
from foreman.runtime.history import History
from foreman.runtime.tools import offered
from foreman.security.redaction import REDACTED, Redactor
from foreman.service.app import Foreman, TaskDetail
from foreman.workspace.worktrees import integration_branch
from protocols import Call, OllamaWords, OpenAIWords
from support import load, read_only_spec, task_spec
from web_stub import MemoryVault, Reply, WebStub, web_stub

KEY = "lab-key-" + "M4n" * 10
OLLAMA = OllamaWords()
HOSTED = OpenAIWords()


def edit(old: int, new: int) -> list[Reply]:
    return [
        OLLAMA.reply("", (Call("Read", {"file_path": "app.py"}),)),
        OLLAMA.reply(
            "",
            (
                Call(
                    "Edit",
                    {
                        "file_path": "app.py",
                        "old_string": f"VALUE = {old}",
                        "new_string": f"VALUE = {new}",
                    },
                ),
            ),
        ),
        OLLAMA.reply(f"Set VALUE to {new}."),
    ]


@pytest.fixture
def local() -> Iterator[WebStub]:
    with web_stub() as stub:
        stub.routes["/api/show"] = OLLAMA.show
        stub.routes["/api/tags"] = Reply({"models": [{"name": "small:1b"}]})
        yield stub


@pytest.fixture
def hosted() -> Iterator[WebStub]:
    with web_stub() as stub:
        stub.routes["/models"] = Reply({"data": [{"id": "big"}]})
        yield stub


@pytest.fixture
def configured(paths: AppPaths, local: WebStub, hosted: WebStub) -> Iterator[Foreman]:
    paths.ensure()
    paths.config_file.write_text(
        f"""
[routing]
default = ["lab:big", "ollama:small:1b"]

[routing.agents]
research = ["ollama:small:1b"]

[providers.ollama]
base_url = "{local.url}"

[providers.lab]
type = "openai-compatible"
base_url = "{hosted.url}"
requires_key = true

[prices."lab:big"]
input_per_million = 2
output_per_million = 10
""",
        encoding="utf-8",
    )
    vault = MemoryVault()
    with Foreman.open(paths, vault=vault) as app:
        yield app


def setup(app: Foreman, repo: Path, spec: dict[str, Any], *backends: str) -> str:
    (task,) = load(app, repo, spec).tasks
    for backend in backends or ("ollama",):
        app.set_backend_allowed(task.project_id, backend, True)
    return task.id


def run(app: Foreman, task_id: str, using: str | None = None) -> TaskDetail:
    asyncio.run(app.run(task_id, using))
    return app.task_detail(task_id)


def test_a_local_model_edits_is_verified_and_accepted(
    configured: Foreman, repo: Path, local: WebStub
) -> None:
    task_id = setup(configured, repo, task_spec())
    local.replies = edit(1, 2)
    detail = run(configured, task_id)

    assert detail.task.status is S.REVIEWING, detail.task.status_detail
    (record,) = detail.runs
    assert (record.backend_id, record.model) == ("ollama", "small:1b")
    assert record.status is RunStatus.SUCCEEDED
    assert (record.usage.input_tokens, record.usage.output_tokens) == (300, 60)
    assert record.usage.estimated_cost_usd is None
    assert "passed over lab:big: no API key saved" in record.selection_reason
    kinds = [e.type for _, e in configured.events(task_reference=task_id, limit=100)]
    assert "engine.tool" in kinds and "engine.result" in kinds
    first = local.bodies("/api/chat")[0]
    assert "Do change" in first["messages"][1]["content"]
    assert OLLAMA.tool_names(first) == {"Read", "Edit", "Write", "Glob", "Grep"}

    configured.review_task(task_id, approved=True)
    branch = integration_branch(detail.task.objective_id)
    assert git(repo, "show", f"{branch}:app.py") == "VALUE = 2"
    assert (repo / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"


def test_a_model_cannot_step_outside_its_task(
    configured: Foreman, repo: Path, local: WebStub, tmp_path: Path
) -> None:
    task_id = setup(configured, repo, task_spec())
    outside = tmp_path / "victim.txt"
    local.replies = [
        OLLAMA.reply("", (Call("Write", {"file_path": str(outside), "content": "x"}),)),
        OLLAMA.reply("", (Call("Write", {"file_path": "extra.py", "content": "x"}),)),
        OLLAMA.reply("", (Call("Bash", {"command": "del *"}),)),
        OLLAMA.reply("I could not."),
    ]
    assert asyncio.run(configured.run(task_id)).attempted
    assert not outside.exists()
    detail = configured.task_detail(task_id)
    assert detail.workspace is not None
    assert not (detail.workspace / "extra.py").exists()
    denied = [e for _, e in configured.events(limit=200) if e.type == "engine.denied"]
    assert [e.payload["name"] for e in denied][:3] == ["Write", "Write", "Bash"]
    results = OLLAMA.tool_results(local.bodies("/api/chat")[3])
    assert all(content.startswith("Refused") for _, content in results)


def test_rework_continues_the_same_conversation(
    configured: Foreman, repo: Path, local: WebStub, paths: AppPaths
) -> None:
    task_id = setup(configured, repo, task_spec())
    local.replies = [*edit(1, 3), *edit(3, 2)]
    detail = run(configured, task_id)

    assert detail.task.status is S.REVIEWING, detail.task.status_detail
    first, second = detail.runs
    assert first.session_id == second.session_id
    history = local.bodies("/api/chat")[3]["messages"]
    assert "failed with exit code 1" in history[-1]["content"]
    assert any(m.get("content") == "Set VALUE to 3." for m in history)
    saved = list(paths.sessions.glob("*.json"))
    assert len(saved) == 1


def test_a_refused_key_falls_back_to_the_next_preference(
    configured: Foreman, repo: Path, local: WebStub, hosted: WebStub
) -> None:
    configured.providers.set_key("lab", KEY)
    task_id = setup(configured, repo, task_spec(), "lab", "ollama")
    hosted.replies = [Reply({"error": {"message": f"key {KEY} rejected"}}, status=401)]
    local.replies = edit(1, 2)
    report = asyncio.run(configured.run(task_id))
    detail = configured.task_detail(task_id)

    assert detail.task.status is S.REVIEWING, detail.task.status_detail
    first, second = detail.runs
    assert (first.backend_id, second.backend_id) == ("lab", "ollama")
    assert first.failure is not None
    assert KEY not in first.failure.message and REDACTED in first.failure.message
    assert "lab:big: stopped" in second.selection_reason
    assert "lab" in report.paused
    # The failure did not cost the task one of its attempts.
    assert detail.task.max_attempts == 4
    assert KEY not in json.dumps([e.payload for _, e in configured.events(limit=200)])


def test_a_limit_falls_back_and_cost_is_estimated(
    configured: Foreman, repo: Path, local: WebStub, hosted: WebStub
) -> None:
    configured.providers.set_key("lab", KEY)
    first = setup(configured, repo, read_only_spec(), "lab", "ollama")
    hosted.replies = [HOSTED.reply("Looks fine.")]
    detail = run(configured, first)
    assert detail.runs[0].usage.estimated_cost_usd == Decimal("0.0004")

    hosted.replies = [Reply(status=429, headers={"retry-after": "999"})]
    local.replies = [OLLAMA.reply("Looks fine too.")]
    second = load(configured, repo, read_only_spec("again")).tasks[0].id
    detail = run(configured, second)
    assert [r.backend_id for r in detail.runs] == ["lab", "ollama"]

    lines = {line.engine: line for line in configured.usage()}
    assert lines["lab:big"].attempts == 2
    assert lines["lab:big"].estimated_cost_usd == Decimal("0.0004")
    assert lines["lab:big"].unreported == 1
    assert lines["ollama:small:1b"].estimated_cost_usd is None


def test_an_engine_without_consent_never_sees_the_project(
    configured: Foreman, repo: Path, local: WebStub, hosted: WebStub
) -> None:
    configured.providers.set_key("lab", KEY)
    task_id = setup(configured, repo, read_only_spec(), "ollama")
    view = configured.route(task_id)
    assert view.chosen == "ollama:small:1b"
    assert view.order == (
        ("lab:big", "the project does not allow it"),
        ("ollama:small:1b", "allowed"),
    )
    local.replies = [OLLAMA.reply("ok")]
    run(configured, task_id)
    assert hosted.received == []


def test_agents_can_have_their_own_preferences(configured: Foreman, repo: Path) -> None:
    task_id = setup(configured, repo, read_only_spec(agent="research"))
    view = configured.route(task_id)
    assert [name for name, _ in view.order] == ["ollama:small:1b"]


def test_one_engine_can_be_requested(configured: Foreman, repo: Path, local: WebStub) -> None:
    task_id = setup(configured, repo, read_only_spec(), "ollama")
    local.replies = [OLLAMA.reply("ok")]
    detail = run(configured, task_id, using="ollama:other:2b")
    assert detail.runs[0].model == "other:2b"


@pytest.mark.parametrize(
    ("using", "reason"),
    [
        ("nobody:x", "unknown provider"),
        ("ollama", "name a model"),
        ("deepseek:x", "no API key saved"),
        ("qwen:x", "no API key saved"),
    ],
)
def test_unusable_requests_say_why(
    configured: Foreman, repo: Path, using: str, reason: str
) -> None:
    task_id = setup(configured, repo, read_only_spec(), "ollama")
    report = asyncio.run(configured.run(task_id, using))
    assert report.attempted == ()
    assert reason in next(iter(report.waiting.values()))


def test_a_project_that_allows_nothing_is_pointed_out(configured: Foreman, repo: Path) -> None:
    (task,) = load(configured, repo, read_only_spec()).tasks
    report = asyncio.run(configured.run())
    ((project, backends),) = report.needs_consent
    assert (project.id, backends) == (task.project_id, ("ollama",))


@pytest.mark.parametrize(
    ("reply", "category"),
    [
        (OLLAMA.reply("cut", stop="length"), "internal"),
        (Reply({"error": "model not found"}, status=404), "unavailable"),
    ],
)
def test_model_failures_end_the_attempt(
    configured: Foreman, repo: Path, local: WebStub, reply: Reply, category: str
) -> None:
    task_id = setup(configured, repo, task_spec())
    local.replies = [reply]
    detail = run(configured, task_id)
    assert detail.runs[0].failure is not None
    assert detail.runs[0].failure.category == category


def test_a_model_without_tools_is_not_used(configured: Foreman, repo: Path, local: WebStub) -> None:
    local.routes["/api/show"] = Reply({"capabilities": ["completion"]})
    task_id = setup(configured, repo, task_spec())
    detail = run(configured, task_id)
    assert detail.runs[0].failure is not None
    assert "cannot use tools" in detail.runs[0].failure.message
    assert local.bodies("/api/chat") == []


def test_a_refusal_is_recorded(configured: Foreman, repo: Path, hosted: WebStub) -> None:
    configured.providers.set_key("lab", KEY)
    task_id = setup(configured, repo, read_only_spec(), "lab")
    hosted.replies = [HOSTED.refusal()] * 3
    detail = run(configured, task_id)
    assert detail.runs[0].failure is not None
    assert detail.runs[0].failure.category == "refused"


def test_a_model_that_never_stops_is_stopped(paths: AppPaths, local: WebStub, repo: Path) -> None:
    paths.ensure()
    paths.config_file.write_text(
        f'[model_agent]\nmax_turns = 2\n[providers.ollama]\nbase_url = "{local.url}"\n',
        encoding="utf-8",
    )
    local.replies = [OLLAMA.reply("", (Call("Glob", {"pattern": "*"}),))] * 2
    with Foreman.open(paths, vault=MemoryVault()) as app:
        task_id = setup(app, repo, task_spec())
        detail = run(app, task_id, using="ollama:small:1b")
    assert detail.runs[0].failure is not None
    assert "limit of 2 turns" in detail.runs[0].failure.message


def test_provider_management(configured: Foreman, hosted: WebStub, local: WebStub) -> None:
    views = {view.name: view for view in configured.providers.overview()}
    assert (views["lab"].key, views["ollama"].key) == ("missing", "not needed")
    status = asyncio.run(configured.check_backend("lab"))
    assert status.state == "unauthenticated"

    assert configured.providers.set_key("lab", KEY) == hosted.url.removeprefix("http://")
    assert {v.name: v.key for v in configured.providers.overview()}["lab"] == "saved"
    assert asyncio.run(configured.providers.models("lab")) == ["big"]
    status = asyncio.run(configured.check_backend("lab"))
    assert "1 models" in status.detail and "no request sent" in status.detail
    assert hosted.bodies("/chat/completions") == []

    hosted.replies = [HOSTED.reply("OK")]
    status = asyncio.run(configured.check_backend("lab", live=True))
    assert status.detail == "big answered a test request"
    assert configured.providers.delete_key("lab")

    with pytest.raises(ConflictError, match="name a model"):
        asyncio.run(configured.check_backend("deepseek", live=True))
    with pytest.raises(NotFoundError):
        asyncio.run(configured.check_backend("nobody"))


@pytest.mark.parametrize(
    ("reply", "state"),
    [
        (Reply(status=401), "unauthenticated"),
        (Reply(status=429, headers={"retry-after": "999"}), "rate_limited"),
        (Reply(status=404), "unreachable"),
    ],
)
def test_health_reports_what_went_wrong(
    configured: Foreman, hosted: WebStub, reply: Reply, state: str
) -> None:
    configured.providers.set_key("lab", KEY)
    hosted.routes["/models"] = reply
    assert asyncio.run(configured.check_backend("lab")).state == state


# Conversation housekeeping


def long_talk() -> Any:
    from foreman.domain.conversation import (
        AssistantMessage,
        Conversation,
        ToolCall,
        ToolMessage,
        ToolResult,
        UserMessage,
    )

    talk = Conversation(system="s", messages=(UserMessage(text="go"),))
    for number in range(5):
        call = ToolCall(id=f"c{number}", name="Read", arguments={})
        result = ToolResult(call_id=f"c{number}", name="Read", content="y" * 4000)
        talk = talk.adding(AssistantMessage(tool_calls=(call,)), ToolMessage(results=(result,)))
    return talk


def test_old_output_is_dropped_to_fit_the_window() -> None:
    talk = long_talk()
    assert fit(talk, offered(True), 100_000) == talk
    shrunk = fit(talk, offered(True), 6_000)
    contents = [m.results[0].content for m in shrunk.messages if m.kind == "tool"]
    assert "removed" in contents[0]
    assert contents[-2:] == ["y" * 4000] * 2
    from foreman.domain.errors import ContextTooLargeError

    with pytest.raises(ContextTooLargeError):
        fit(talk, offered(True), 1_000)


def test_saved_conversations_are_redacted_and_bound_to_their_model(tmp_path: Path) -> None:
    from foreman.domain.conversation import AssistantMessage, ToolCall, UserMessage

    secret = "sk-" + "Hj2" * 14
    history = History(tmp_path, Redactor())
    clean = AssistantMessage(text="fine", native={"role": "assistant", "content": "fine"})
    dirty = AssistantMessage(
        text=f"key {secret}",
        tool_calls=(ToolCall(id="c", name="Write", arguments={"content": secret}),),
        native={"content": secret},
    )
    talk = long_talk().adding(clean, UserMessage(text=f"use {secret}"), dirty)
    session = "0" * 32
    history.save(session, "lab", "big", talk)

    assert secret not in (tmp_path / f"{session}.json").read_text(encoding="utf-8")
    restored = history.load(session, "lab", "big")
    assert restored is not None
    assert restored.messages[-3] == clean
    last = restored.messages[-1]
    assert isinstance(last, AssistantMessage) and last.native is None
    assert history.load(session, "lab", "other") is None
    assert history.load(session, "ollama", "big") is None
    assert history.load("../" + session, "lab", "big") is None
    assert history.load("1" * 32, "lab", "big") is None
    (tmp_path / f"{session}.json").write_text("{broken", encoding="utf-8")
    assert history.load(session, "lab", "big") is None
