"""Every adapter must behave the same way. Each runs against a local stand-in."""

import asyncio
from collections.abc import Iterator
from typing import Any

import pytest

from foreman.config.settings import ProviderSettings
from foreman.domain.backend import Capability
from foreman.domain.conversation import (
    AssistantMessage,
    Conversation,
    ModelTurn,
    StopReason,
    ToolCall,
    ToolMessage,
    ToolResult,
    ToolSpec,
    UserMessage,
)
from foreman.domain.errors import (
    AuthenticationError,
    BackendError,
    BackendUnavailableError,
    ContextTooLargeError,
    RateLimitError,
)
from foreman.domain.provider import ModelProvider
from foreman.providers.catalog import BuildContext, build_provider, provider_specs
from foreman.security.credentials import SecretStore
from foreman.security.redaction import Redactor
from protocols import AnthropicWords, Call, OllamaWords, OpenAIWords, Words
from web_stub import MemoryVault, Reply, WebStub, web_stub

KEY = "test-key-" + "Zx9" * 12
TOOL = ToolSpec(
    name="Read",
    description="Read a file",
    parameters={"type": "object", "properties": {"file_path": {"type": "string"}}},
)
HELLO = Conversation(system="Be careful.", messages=(UserMessage(text="Read a.txt"),))
ALL: tuple[Words, ...] = (OpenAIWords(), AnthropicWords(), OllamaWords())


def make(words: Words, url: str, **settings: Any) -> ModelProvider:
    name = {"openai-compatible": "custom", "anthropic": "anthropic", "ollama": "ollama"}[words.kind]
    own: dict[str, Any] = {"base_url": url, **settings}
    if words.kind == "openai-compatible":
        own |= {"type": words.kind, "requires_key": True}
    spec = provider_specs({name: ProviderSettings(**own)})[name]
    redactor = Redactor()
    vault = MemoryVault()
    secrets = SecretStore(redactor, vault)
    if spec.requires_key and spec.key_account:
        secrets.set(spec.key_account, KEY)
    return build_provider(spec, BuildContext(redactor, secrets))


@pytest.fixture(params=ALL, ids=lambda words: str(words.kind))
def words(request: pytest.FixtureRequest) -> Words:
    chosen: Words = request.param
    return chosen


@pytest.fixture
def stub(words: Words) -> Iterator[WebStub]:
    with web_stub() as server:
        if isinstance(words, OllamaWords):
            server.routes["/api/show"] = words.show
        yield server


def complete(
    provider: ModelProvider, talk: Conversation = HELLO, tools: tuple[ToolSpec, ...] = (TOOL,)
) -> ModelTurn:
    return asyncio.run(provider.complete("some-model", talk, tools))


def test_a_tool_request_and_its_answer_round_trip(words: Words, stub: WebStub) -> None:
    stub.replies = [
        words.reply("Reading.", (Call("Read", {"file_path": "a.txt"}),)),
        words.reply("It says hello."),
    ]
    provider = make(words, stub.url)

    first = complete(provider)
    assert first.stop is StopReason.TOOL_USE
    (call,) = first.message.tool_calls
    assert (call.name, call.arguments, call.problem) == ("Read", {"file_path": "a.txt"}, None)
    assert call.id
    assert (first.usage.input_tokens, first.usage.output_tokens) == (100, 20)

    result = ToolResult(call_id=call.id, name="Read", content="hello")
    talk = HELLO.adding(first.message, ToolMessage(results=(result,)))
    second = complete(provider, talk)
    assert (second.stop, second.message.text) == (StopReason.END, "It says hello.")

    sent = stub.bodies(words.path)
    assert sent[0]["model"] == "some-model"
    assert words.tool_names(sent[0]) == {"Read"}
    identity = "Read" if isinstance(words, OllamaWords) else call.id
    assert words.tool_results(sent[1]) == [(identity, "hello")]
    assert "Be careful." in str(sent[1])


def test_history_without_native_parts_can_still_be_sent(words: Words, stub: WebStub) -> None:
    stub.replies = [words.reply("ok")]
    call = ToolCall(id="c1", name="Read", arguments={"file_path": "a"})
    talk = HELLO.adding(
        AssistantMessage(text="looking", tool_calls=(call,)),
        ToolMessage(results=(ToolResult(call_id="c1", name="Read", content="x", is_error=True),)),
        AssistantMessage(text="done"),
        UserMessage(text="again"),
    )
    assert complete(make(words, stub.url), talk, ()).message.text == "ok"
    body = stub.bodies(words.path)[0]
    assert "tools" not in body
    assert "looking" in str(body) and "again" in str(body)


def test_cut_off_replies_are_marked(words: Words, stub: WebStub) -> None:
    stub.replies = [words.cut_off()]
    assert complete(make(words, stub.url)).stop is StopReason.LENGTH


@pytest.mark.parametrize(
    ("status", "message", "kind"),
    [
        (401, "bad key", AuthenticationError),
        (402, "insufficient balance", AuthenticationError),
        (403, "not allowed", AuthenticationError),
        (404, "model not found", BackendUnavailableError),
        (429, "slow down", RateLimitError),
        (400, "this model's maximum context length is 10", ContextTooLargeError),
        (400, "bad request", BackendError),
        (503, "busy", BackendUnavailableError),
    ],
)
def test_failures_mean_the_same_everywhere(
    words: Words, stub: WebStub, status: int, message: str, kind: type[BackendError]
) -> None:
    error = Reply({"error": {"message": message}}, status=status, headers={"retry-after": "0"})
    stub.replies = [error] * 3
    with pytest.raises(kind) as caught:
        complete(make(words, stub.url))
    assert type(caught.value) is kind
    assert message in str(caught.value)


def test_nonsense_is_reported_not_crashed_on(words: Words, stub: WebStub) -> None:
    stub.replies = [Reply({"surprise": True})]
    with pytest.raises(BackendUnavailableError, match="unexpected reply"):
        complete(make(words, stub.url))


def test_the_key_travels_only_where_it_should(words: Words, stub: WebStub) -> None:
    stub.replies = [words.reply("ok")]
    complete(make(words, stub.url))
    sent = next(r for r in stub.received if r.path == words.path)
    if isinstance(words, OllamaWords):
        assert "authorization" not in sent.headers
    else:
        assert sent.headers["authorization"] == f"Bearer {KEY}"
        assert KEY not in str(sent.body)


@pytest.mark.parametrize("words", [OpenAIWords(), AnthropicWords()], ids=lambda w: str(w.kind))
def test_refusals_are_recognised(words: OpenAIWords | AnthropicWords) -> None:
    with web_stub() as stub:
        stub.replies = [words.refusal()]
        assert complete(make(words, stub.url)).stop is StopReason.REFUSAL


# OpenAI-compatible details


def test_openai_style_extra_fields_are_returned_unchanged() -> None:
    words = OpenAIWords()
    message = {
        "role": "assistant",
        "content": None,
        "reasoning_content": "thinking...",
        "annotations": [],
        "tool_calls": [
            {
                "type": "function",
                "function": {"name": "Read", "arguments": "{not json"},
                "extra_content": {"google": {"thought_signature": "sig-xyz"}},
            }
        ],
    }
    with web_stub() as stub:
        stub.replies = [
            Reply({"choices": [{"message": message, "finish_reason": "tool_calls"}]}),
            words.reply("ok"),
        ]
        provider = make(words, stub.url, max_output_tokens=99)
        first = complete(provider)
        (call,) = first.message.tool_calls
        assert call.problem == "the arguments were not valid JSON"
        assert first.usage.input_tokens is None
        result = ToolResult(call_id=call.id, name="Read", content="e", is_error=True)
        complete(provider, HELLO.adding(first.message, ToolMessage(results=(result,))))
        echoed = stub.bodies(words.path)[1]["messages"][2]
        assert echoed["reasoning_content"] == "thinking..."
        assert echoed["tool_calls"][0]["extra_content"]["google"]["thought_signature"] == "sig-xyz"
        # A missing id is supplied, and the result refers to the same one.
        assert echoed["tool_calls"][0]["id"] == call.id
        assert "annotations" not in echoed and "content" not in echoed
        assert stub.bodies(words.path)[0]["max_tokens"] == 99


def test_openai_itself_uses_the_newer_limit_field() -> None:
    redactor = Redactor()
    vault = MemoryVault()
    secrets = SecretStore(redactor, vault)
    with web_stub() as stub:
        spec = provider_specs({"openai": ProviderSettings(base_url=stub.url, max_output_tokens=7)})[
            "openai"
        ]
        assert spec.key_account
        secrets.set(spec.key_account, KEY)
        stub.replies = [OpenAIWords().reply("ok")]
        complete(build_provider(spec, BuildContext(redactor, secrets)))
        assert stub.received[0].body["max_completion_tokens"] == 7


# Anthropic details


def test_anthropic_headers_thinking_blocks_and_window() -> None:
    words = AnthropicWords()
    with web_stub() as stub:
        stub.replies = [
            words.reply("", (Call("Read", {"file_path": "a"}),)),
            words.reply("ok"),
            words.reply("", stop="model_context_window_exceeded"),
        ]
        provider = make(words, stub.url, workspace_id="wrkspc_1")
        first = complete(provider)
        result = ToolResult(call_id="call_1", name="Read", content="x")
        talk = HELLO.adding(first.message, ToolMessage(results=(result,)))
        complete(provider, talk)
        headers = stub.received[0].headers
        assert headers["anthropic-version"] == "2026-10-21"
        assert headers["anthropic-workspace-id"] == "wrkspc_1"
        body = stub.received[1].body
        assert body["max_tokens"] == 8192
        assert "temperature" not in body
        assert body["messages"][1]["content"][0]["signature"] == "sig-abc"
        with pytest.raises(ContextTooLargeError):
            complete(provider)


# Ollama details


def ollama(stub: WebStub, show: Reply, **settings: Any) -> ModelProvider:
    stub.routes["/api/show"] = show
    return make(OllamaWords(), stub.url, **settings)


def test_ollama_sets_the_window_and_turns_thinking_off() -> None:
    words = OllamaWords()
    with web_stub() as stub:
        provider = ollama(stub, words.show, context_tokens=4000, max_output_tokens=50)
        stub.replies = [words.reply("ok"), words.reply("ok")]
        complete(provider)
        complete(provider)
        body = stub.bodies(words.path)[0]
        assert body["options"] == {"num_ctx": 4000, "num_predict": 50}
        assert body["think"] is False
        assert body["stream"] is False
        # The model's description is fetched once.
        assert len(stub.bodies("/api/show")) == 1


def test_ollama_describes_what_a_model_can_do() -> None:
    show = Reply(
        {"capabilities": ["completion", "vision"], "model_info": {"x.context_length": 9999}}
    )
    with web_stub() as stub:
        provider = ollama(stub, show)
        described = asyncio.run(provider.describe("plain"))
        assert described.context_window == 9999
        assert Capability.TOOL_USE not in described.capabilities
        assert Capability.VISION in described.capabilities
        assert not described.sends_data_offsite
        stub.replies = [OllamaWords().reply("ok")]
        complete(provider)
        assert "think" not in stub.bodies("/api/chat")[0]


def test_ollama_reports_lost_context() -> None:
    words = OllamaWords()
    with web_stub() as stub:
        provider = ollama(stub, words.show, context_tokens=100)
        stub.replies = [words.reply("ok")]
        with pytest.raises(ContextTooLargeError, match="window"):
            complete(provider)


@pytest.mark.parametrize(
    ("model", "show"),
    [
        ("big:cloud", {"capabilities": ["tools"]}),
        ("innocent", {"capabilities": ["tools"], "remote_host": "https://ollama.com"}),
    ],
)
def test_local_ollama_refuses_hosted_models(model: str, show: dict[str, Any]) -> None:
    with web_stub() as stub:
        provider = ollama(stub, Reply(show))
        with pytest.raises(BackendUnavailableError, match="ollama-cloud"):
            asyncio.run(provider.describe(model))
        assert stub.bodies("/api/chat") == []


def test_hosted_and_local_ollama_models_are_listed_separately() -> None:
    tags = Reply(
        {"models": [{"name": "local:1b"}, {"name": "big:cloud"}, {"name": "x", "remote_host": "h"}]}
    )
    with web_stub() as stub:
        stub.routes["/api/tags"] = tags
        redactor = Redactor()
        context = BuildContext(redactor, SecretStore(redactor, MemoryVault()))
        own = {name: ProviderSettings(base_url=stub.url) for name in ("ollama", "ollama-cloud")}
        specs = provider_specs(own)
        local = build_provider(specs["ollama"], context)
        cloud = build_provider(specs["ollama-cloud"], context)
        assert asyncio.run(local.list_models()) == ["local:1b"]
        assert asyncio.run(cloud.list_models()) == ["big:cloud", "x"]
        described = asyncio.run(
            ollama(stub, Reply({"capabilities": ["tools"]})).describe("local:1b")
        )
        assert described.context_window == 16384


@pytest.mark.parametrize(
    ("words", "path"), [(OpenAIWords(), "/models"), (AnthropicWords(), "/v1/models?limit=1000")]
)
def test_hosted_providers_list_and_describe(words: Words, path: str) -> None:
    with web_stub() as stub:
        stub.routes[path] = Reply({"data": [{"id": "b"}, {"id": "a"}, {"nope": 1}]})
        provider = make(words, stub.url, context_tokens=5000)
        assert asyncio.run(provider.list_models()) == ["a", "b"]
        described = asyncio.run(provider.describe("a"))
        assert described.context_window == 5000
        # A server on this computer does not send data away.
        assert not described.sends_data_offsite
