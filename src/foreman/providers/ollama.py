"""Ollama, through its own API.

Two backends share this adapter. ``ollama`` runs models on this computer and
refuses anything that would leave it. ``ollama-cloud`` allows Ollama's hosted
models, which needs separate consent because project content goes out.

Ollama silently drops the start of a conversation that exceeds the window it was
given, so the window is always set explicitly and checked.
"""

from collections.abc import Sequence
from typing import Any

from foreman.domain.backend import Capability, ModelDescriptor
from foreman.domain.conversation import (
    AssistantMessage,
    Conversation,
    ModelTurn,
    StopReason,
    ToolMessage,
    ToolSpec,
    UserMessage,
)
from foreman.domain.errors import BackendUnavailableError, ConfigError, ContextTooLargeError
from foreman.domain.run import Usage
from foreman.providers.http import ApiClient, is_loopback
from foreman.providers.parsing import count, items, mapping, text, tool_call, unreadable

DEFAULT_CONTEXT_TOKENS = 16_384


def _is_cloud(name: str, details: dict[str, Any]) -> bool:
    return bool(details.get("remote_host") or details.get("remote_model")) or name.endswith(
        (":cloud", "-cloud")
    )


class OllamaProvider:
    def __init__(
        self,
        client: ApiClient,
        *,
        cloud: bool = False,
        context_tokens: int | None = None,
        max_output_tokens: int | None = None,
        think: bool = False,
    ) -> None:
        if not is_loopback(client.base_url):
            raise ConfigError("Ollama must be on this computer (a localhost address)")
        self._client = client
        self._cloud = cloud
        self._context_tokens = context_tokens or DEFAULT_CONTEXT_TOKENS
        self._max_output_tokens = max_output_tokens
        self._think = think
        self._described: dict[str, ModelDescriptor] = {}
        self._thinks: dict[str, bool] = {}

    @property
    def backend_id(self) -> str:
        return self._client.backend_id

    async def list_models(self) -> list[str]:
        reply = await self._client.request("GET", "/api/tags")
        models = [mapping(entry) for entry in items(reply.get("models"))]
        return sorted(
            name
            for model in models
            if (name := text(model.get("name"))) and _is_cloud(name, model) == self._cloud
        )

    async def describe(self, model: str) -> ModelDescriptor:
        if known := self._described.get(model):
            return known
        reply = await self._client.request("POST", "/api/show", {"model": model})
        remote = _is_cloud(model, reply)
        if remote and not self._cloud:
            raise BackendUnavailableError(
                f"{model} runs on Ollama's servers; use the 'ollama-cloud' backend for it",
                backend_id=self.backend_id,
            )
        features = {text(item) for item in items(reply.get("capabilities"))}
        capabilities = {Capability.USAGE_REPORTING}
        if "tools" in features:
            capabilities.add(Capability.TOOL_USE)
        if "vision" in features:
            capabilities.add(Capability.VISION)
        largest = next(
            (
                number
                for key, value in mapping(reply.get("model_info")).items()
                if key.endswith(".context_length") and (number := count(value))
            ),
            None,
        )
        window = min(self._context_tokens, largest) if largest else self._context_tokens
        descriptor = ModelDescriptor(
            model=model,
            context_window=window,
            capabilities=frozenset(capabilities),
            sends_data_offsite=remote,
        )
        self._described[model] = descriptor
        self._thinks[model] = "thinking" in features
        return descriptor

    @staticmethod
    def _messages(conversation: Conversation) -> list[dict[str, Any]]:
        messages: list[dict[str, Any]] = [{"role": "system", "content": conversation.system}]
        for message in conversation.messages:
            match message:
                case UserMessage():
                    messages.append({"role": "user", "content": message.text})
                case AssistantMessage() if isinstance(message.native, dict):
                    messages.append(dict(message.native))
                case AssistantMessage():
                    entry: dict[str, Any] = {"role": "assistant", "content": message.text}
                    if message.tool_calls:
                        entry["tool_calls"] = [
                            {"function": {"name": c.name, "arguments": c.arguments}}
                            for c in message.tool_calls
                        ]
                    messages.append(entry)
                case ToolMessage():
                    messages += [
                        {"role": "tool", "tool_name": r.name, "content": r.content}
                        for r in message.results
                    ]
        return messages

    async def complete(
        self, model: str, conversation: Conversation, tools: Sequence[ToolSpec]
    ) -> ModelTurn:
        descriptor = await self.describe(model)
        window = descriptor.context_window or self._context_tokens
        options: dict[str, Any] = {"num_ctx": window}
        if self._max_output_tokens:
            options["num_predict"] = self._max_output_tokens
        body: dict[str, Any] = {
            "model": model,
            "messages": self._messages(conversation),
            "stream": False,
            "options": options,
        }
        if self._thinks.get(model):
            body["think"] = self._think
        if tools:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t.name,
                        "description": t.description,
                        "parameters": t.parameters,
                    },
                }
                for t in tools
            ]
        reply = await self._client.request("POST", "/api/chat", body)

        raw = mapping(reply.get("message"))
        if not raw:
            raise unreadable(self.backend_id, "no message")
        input_tokens = count(reply.get("prompt_eval_count"))
        if input_tokens is not None and input_tokens >= window:
            raise ContextTooLargeError(
                f"the conversation filled the {window} token window, so part of it was lost",
                backend_id=self.backend_id,
            )
        calls = tuple(
            tool_call(
                mapping(call).get("id"),
                mapping(mapping(call).get("function")).get("name"),
                mapping(mapping(call).get("function")).get("arguments"),
            )
            for call in items(raw.get("tool_calls"))
        )
        stop = (
            StopReason.LENGTH
            if reply.get("done_reason") == "length"
            else StopReason.TOOL_USE
            if calls
            else StopReason.END
        )
        native = {
            key: raw[key]
            for key in ("content", "thinking", "tool_calls")
            if raw.get(key) is not None
        }
        native["role"] = "assistant"
        return ModelTurn(
            message=AssistantMessage(
                text=text(raw.get("content")), tool_calls=calls, native=native
            ),
            stop=stop,
            usage=Usage(input_tokens=input_tokens, output_tokens=count(reply.get("eval_count"))),
        )
