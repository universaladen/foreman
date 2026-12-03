"""The Claude API (Messages), signed in with an API key.

This is separate from the ``claude-code`` backend, which uses a Claude plan.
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
from foreman.domain.errors import ContextTooLargeError
from foreman.domain.run import Usage
from foreman.providers.http import ApiClient, is_loopback
from foreman.providers.parsing import count, items, mapping, text, tool_call, total, unreadable

API_VERSION = "2026-10-21"
_DEFAULT_MAX_OUTPUT = 8192


class AnthropicProvider:
    def __init__(
        self,
        client: ApiClient,
        *,
        context_tokens: int | None = None,
        max_output_tokens: int | None = None,
    ) -> None:
        self._client = client
        self._context_tokens = context_tokens
        self._max_output_tokens = max_output_tokens or _DEFAULT_MAX_OUTPUT

    @property
    def backend_id(self) -> str:
        return self._client.backend_id

    async def list_models(self) -> list[str]:
        reply = await self._client.request("GET", "/v1/models?limit=1000")
        return sorted(
            name for entry in items(reply.get("data")) if (name := text(mapping(entry).get("id")))
        )

    async def describe(self, model: str) -> ModelDescriptor:
        return ModelDescriptor(
            model=model,
            context_window=self._context_tokens,
            capabilities=frozenset({Capability.TOOL_USE, Capability.USAGE_REPORTING}),
            sends_data_offsite=not is_loopback(self._client.base_url),
        )

    @staticmethod
    def _messages(conversation: Conversation) -> list[dict[str, Any]]:
        messages: list[dict[str, Any]] = []
        for message in conversation.messages:
            match message:
                case UserMessage():
                    messages.append({"role": "user", "content": message.text})
                case AssistantMessage() if isinstance(message.native, list):
                    # Includes any thinking blocks, which must come back unchanged.
                    messages.append({"role": "assistant", "content": message.native})
                case AssistantMessage():
                    blocks: list[dict[str, Any]] = []
                    if message.text:
                        blocks.append({"type": "text", "text": message.text})
                    blocks += [
                        {"type": "tool_use", "id": c.id, "name": c.name, "input": c.arguments}
                        for c in message.tool_calls
                    ]
                    messages.append({"role": "assistant", "content": blocks})
                case ToolMessage():
                    results = [
                        {
                            "type": "tool_result",
                            "tool_use_id": r.call_id,
                            "content": r.content,
                            "is_error": r.is_error,
                        }
                        for r in message.results
                    ]
                    messages.append({"role": "user", "content": results})
        return messages

    async def complete(
        self, model: str, conversation: Conversation, tools: Sequence[ToolSpec]
    ) -> ModelTurn:
        body: dict[str, Any] = {
            "model": model,
            "max_tokens": self._max_output_tokens,
            "system": conversation.system,
            "messages": self._messages(conversation),
        }
        if tools:
            body["tools"] = [
                {"name": t.name, "description": t.description, "input_schema": t.parameters}
                for t in tools
            ]
        reply = await self._client.request("POST", "/v1/messages", body)

        content = items(reply.get("content"))
        reason = text(reply.get("stop_reason"))
        if reason == "model_context_window_exceeded":
            raise ContextTooLargeError(
                "the conversation no longer fits the model", backend_id=self.backend_id
            )
        if not content and reason not in ("end_turn", "refusal", "max_tokens"):
            raise unreadable(self.backend_id, "no content")
        blocks = [mapping(block) for block in content]
        calls = tuple(
            tool_call(b.get("id"), b.get("name"), b.get("input"))
            for b in blocks
            if b.get("type") == "tool_use"
        )
        words = "".join(text(b.get("text")) for b in blocks if b.get("type") == "text")
        stop = (
            StopReason.REFUSAL
            if reason == "refusal"
            else StopReason.LENGTH
            if reason == "max_tokens"
            else StopReason.TOOL_USE
            if calls
            else StopReason.END
        )
        usage = mapping(reply.get("usage"))
        return ModelTurn(
            message=AssistantMessage(text=words, tool_calls=calls, native=content or None),
            stop=stop,
            usage=Usage(
                input_tokens=total(
                    usage.get("input_tokens"),
                    usage.get("cache_creation_input_tokens"),
                    usage.get("cache_read_input_tokens"),
                ),
                output_tokens=count(usage.get("output_tokens")),
            ),
        )
