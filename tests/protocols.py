"""How each provider API words the same replies. Shapes follow their documentation."""

import json
from dataclasses import dataclass
from typing import Any

from web_stub import Reply


@dataclass(frozen=True)
class Call:
    name: str
    arguments: dict[str, Any]
    id: str = "call_1"


class OpenAIWords:
    kind = "openai-compatible"
    path = "/chat/completions"

    def reply(self, text: str = "", calls: tuple[Call, ...] = (), stop: str | None = None) -> Reply:
        message: dict[str, Any] = {"role": "assistant", "content": text, "refusal": None}
        if calls:
            message["tool_calls"] = [
                {
                    "id": c.id,
                    "type": "function",
                    "function": {"name": c.name, "arguments": json.dumps(c.arguments)},
                }
                for c in calls
            ]
        finish = stop or ("tool_calls" if calls else "stop")
        return Reply(
            {
                "choices": [{"message": message, "finish_reason": finish}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 20},
            }
        )

    def cut_off(self) -> Reply:
        return self.reply("partial", stop="length")

    def refusal(self) -> Reply:
        return self.reply("I will not.", stop="content_filter")

    def tool_results(self, body: Any) -> list[tuple[str, str]]:
        return [(m["tool_call_id"], m["content"]) for m in body["messages"] if m["role"] == "tool"]

    def tool_names(self, body: Any) -> set[str]:
        return {tool["function"]["name"] for tool in body.get("tools", [])}


class AnthropicWords:
    kind = "anthropic"
    path = "/v1/messages"

    def reply(self, text: str = "", calls: tuple[Call, ...] = (), stop: str | None = None) -> Reply:
        content: list[dict[str, Any]] = [
            {"type": "thinking", "thinking": "hm", "signature": "sig-abc"}
        ]
        if text:
            content.append({"type": "text", "text": text})
        content += [
            {"type": "tool_use", "id": c.id, "name": c.name, "input": c.arguments} for c in calls
        ]
        return Reply(
            {
                "content": content,
                "stop_reason": stop or ("tool_use" if calls else "end_turn"),
                "usage": {
                    "input_tokens": 60,
                    "cache_creation_input_tokens": 30,
                    "cache_read_input_tokens": 10,
                    "output_tokens": 20,
                },
            }
        )

    def cut_off(self) -> Reply:
        return self.reply("partial", stop="max_tokens")

    def refusal(self) -> Reply:
        return self.reply("I will not.", stop="refusal")

    def tool_results(self, body: Any) -> list[tuple[str, str]]:
        return [
            (block["tool_use_id"], block["content"])
            for message in body["messages"]
            if isinstance(message["content"], list)
            for block in message["content"]
            if block["type"] == "tool_result"
        ]

    def tool_names(self, body: Any) -> set[str]:
        return {tool["name"] for tool in body.get("tools", [])}


class OllamaWords:
    kind = "ollama"
    path = "/api/chat"
    show = Reply(
        {
            "capabilities": ["completion", "tools", "thinking"],
            "model_info": {"qwen.context_length": 262144},
        }
    )

    def reply(self, text: str = "", calls: tuple[Call, ...] = (), stop: str | None = None) -> Reply:
        message: dict[str, Any] = {"role": "assistant", "content": text}
        if calls:
            message["tool_calls"] = [
                {"id": c.id, "function": {"name": c.name, "arguments": c.arguments}} for c in calls
            ]
        return Reply(
            {
                "message": message,
                "done": True,
                "done_reason": stop or "stop",
                "prompt_eval_count": 100,
                "eval_count": 20,
            }
        )

    def cut_off(self) -> Reply:
        return self.reply("partial", stop="length")

    def tool_results(self, body: Any) -> list[tuple[str, str]]:
        # Ollama pairs results with calls by order and tool name, not by id.
        return [(m["tool_name"], m["content"]) for m in body["messages"] if m["role"] == "tool"]

    def tool_names(self, body: Any) -> set[str]:
        return {tool["function"]["name"] for tool in body.get("tools", [])}


Words = OpenAIWords | AnthropicWords | OllamaWords
