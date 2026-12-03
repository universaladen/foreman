"""Any service with an OpenAI-style ``/chat/completions`` API.

Used for OpenAI, DeepSeek, Moonshot (Kimi), Gemini, Qwen and servers you add.
"""

import json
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
from foreman.domain.run import Usage
from foreman.providers.http import ApiClient, is_loopback
from foreman.providers.parsing import count, items, mapping, text, tool_call, unreadable

# Fields of a reply that must accompany it when it is sent back. Some services
# reject a follow-up request that drops their reasoning or signatures.
_ECHOED = ("role", "content", "tool_calls", "reasoning_content", "extra_content")


class OpenAICompatibleProvider:
    def __init__(
        self,
        client: ApiClient,
        *,
        context_tokens: int | None = None,
        max_output_tokens: int | None = None,
        output_limit_field: str = "max_tokens",
    ) -> None:
        self._client = client
        self._context_tokens = context_tokens
        self._max_output_tokens = max_output_tokens
        self._output_limit_field = output_limit_field

    @property
    def backend_id(self) -> str:
        return self._client.backend_id

    async def list_models(self) -> list[str]:
        reply = await self._client.request("GET", "/models")
        return sorted(
            name for entry in items(reply.get("data")) if (name := text(mapping(entry).get("id")))
        )

    async def describe(self, model: str) -> ModelDescriptor:
        # These APIs do not report capabilities in a common way. Tool use is
        # assumed; a model without it answers with an error on the first request.
        return ModelDescriptor(
            model=model,
            context_window=self._context_tokens,
            capabilities=frozenset({Capability.TOOL_USE, Capability.USAGE_REPORTING}),
            sends_data_offsite=not is_loopback(self._client.base_url),
        )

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
                            {
                                "id": call.id,
                                "type": "function",
                                "function": {"name": call.name, "arguments": _dump(call.arguments)},
                            }
                            for call in message.tool_calls
                        ]
                    messages.append(entry)
                case ToolMessage():
                    messages += [
                        {"role": "tool", "tool_call_id": r.call_id, "content": r.content}
                        for r in message.results
                    ]
        return messages

    async def complete(
        self, model: str, conversation: Conversation, tools: Sequence[ToolSpec]
    ) -> ModelTurn:
        body: dict[str, Any] = {
            "model": model,
            "messages": self._messages(conversation),
            "stream": False,
        }
        if tools:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": tool.name,
                        "description": tool.description,
                        "parameters": tool.parameters,
                    },
                }
                for tool in tools
            ]
        if self._max_output_tokens:
            body[self._output_limit_field] = self._max_output_tokens
        reply = await self._client.request("POST", "/chat/completions", body)

        choices = items(reply.get("choices"))
        if not choices:
            raise unreadable(self.backend_id, "no choices")
        choice = mapping(choices[0])
        raw = mapping(choice.get("message"))
        if not raw:
            raise unreadable(self.backend_id, "no message")
        calls = tuple(
            tool_call(
                mapping(call).get("id"),
                mapping(mapping(call).get("function")).get("name"),
                mapping(mapping(call).get("function")).get("arguments"),
            )
            for call in items(raw.get("tool_calls"))
        )
        native = {key: raw[key] for key in _ECHOED if raw.get(key) is not None}
        native["role"] = "assistant"
        # A call without an id was given one; the echoed copy must agree.
        if calls:
            native["tool_calls"] = [
                {**mapping(original), "id": call.id}
                for original, call in zip(items(raw.get("tool_calls")), calls, strict=True)
            ]
        finish = text(choice.get("finish_reason"))
        refusal = text(raw.get("refusal"))
        stop = (
            StopReason.REFUSAL
            if refusal or finish == "content_filter"
            else StopReason.LENGTH
            if finish == "length"
            else StopReason.TOOL_USE
            if calls
            else StopReason.END
        )
        usage = mapping(reply.get("usage"))
        return ModelTurn(
            message=AssistantMessage(
                text=text(raw.get("content")) or refusal, tool_calls=calls, native=native
            ),
            stop=stop,
            usage=Usage(
                input_tokens=count(usage.get("prompt_tokens")),
                output_tokens=count(usage.get("completion_tokens")),
            ),
        )


def _dump(arguments: object) -> str:
    return json.dumps(arguments, ensure_ascii=False)
