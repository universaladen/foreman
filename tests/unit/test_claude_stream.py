"""Reading Claude Code's output. The shapes copy what version 2.1.332 prints."""

import json
from decimal import Decimal
from typing import Any

import pytest

from foreman.domain.errors import (
    AuthenticationError,
    BackendError,
    BackendUnavailableError,
    ContextTooLargeError,
    RateLimitError,
    RefusalError,
)
from foreman.providers.claude_code.stream import (
    ErrorNotice,
    Init,
    Outcome,
    Retry,
    Text,
    ToolUse,
    failure,
    parse_line,
)

# The reply to a refused subscription sign-in, shortened.
REFUSED = {
    "type": "result",
    "subtype": "success",
    "is_error": True,
    "api_error_status": 403,
    "api_error_code": "oauth_not_allowed_for_organization",
    "result": "Claude Code can't use your Claude subscription",
    "num_turns": 1,
    "total_cost_usd": 0,
    "usage": {"input_tokens": 0, "output_tokens": 0},
    "permission_denials": [],
}


def one(data: dict[str, Any]) -> Any:
    (message,) = parse_line(json.dumps(data))
    return message


def test_init() -> None:
    message = one(
        {
            "type": "system",
            "subtype": "init",
            "session_id": "abc",
            "model": "claude-haiku",
            "apiKeySource": "none",
            "served_by_anthropic": True,
            "permissionMode": "dontAsk",
            "tools": ["Read"],
            "mcp_servers": [],
        }
    )
    assert message == Init("abc", "claude-haiku", "none", True, "dontAsk", ("Read",), ())


def test_assistant_blocks_and_error_category() -> None:
    messages = parse_line(
        json.dumps(
            {
                "type": "assistant",
                "error": "rate_limit",
                "message": {
                    "content": [
                        {"type": "text", "text": "hi"},
                        {"type": "tool_use", "name": "Read", "input": {"file_path": "a"}},
                        {"type": "tool_use", "name": "Grep", "input": {"pattern": "p"}},
                        {"type": "thinking"},
                        "odd",
                    ]
                },
            }
        )
    )
    assert messages == [
        Text("hi"),
        ToolUse("Read", "a"),
        ToolUse("Grep", "p"),
        ErrorNotice("rate_limit"),
    ]


def test_result_counts_cached_input_and_denials() -> None:
    outcome = one(
        {
            "type": "result",
            "subtype": "success",
            "is_error": False,
            "result": "done",
            "num_turns": 3,
            "total_cost_usd": 0.25,
            "usage": {
                "input_tokens": 10,
                "cache_creation_input_tokens": 20,
                "cache_read_input_tokens": 30,
                "output_tokens": 5,
            },
            "permission_denials": [
                {"tool_name": "Write", "tool_input": {"file_path": "x"}},
                "odd",
            ],
        }
    )
    assert (outcome.usage.input_tokens, outcome.usage.output_tokens) == (60, 5)
    assert outcome.usage.estimated_cost_usd == Decimal("0.25")
    assert outcome.denied == (ToolUse("Write", "x"),)


def test_missing_figures_stay_unknown() -> None:
    outcome = one({"type": "result", "errors": ["No conversation found", 2]})
    assert outcome.is_error
    assert outcome.message.startswith("No conversation found")
    assert (outcome.usage.input_tokens, outcome.usage.estimated_cost_usd) == (None, None)


def test_retry() -> None:
    retry = one({"type": "system", "subtype": "api_retry", "attempt": 2, "error": "overloaded"})
    assert retry == Retry(2, "overloaded")


@pytest.mark.parametrize(
    "line",
    [
        "",
        "not json",
        "[1]",
        '{"type": "user"}',
        '{"type": "system", "subtype": "other"}',
        '{"type": "assistant"}',
        '{"type": "new_kind"}',
    ],
)
def test_unknown_lines_are_ignored(line: str) -> None:
    assert parse_line(line) == []


def outcome(**changes: Any) -> Outcome:
    result = one({**REFUSED, **changes})
    assert isinstance(result, Outcome)
    return result


def test_the_subscription_refusal_is_a_sign_in_problem() -> None:
    error = failure(outcome(), "oauth_org_not_allowed", "")
    assert isinstance(error, AuthenticationError)
    assert "can't use your Claude subscription" in str(error)


@pytest.mark.parametrize(
    ("changes", "category", "kind"),
    [
        ({"api_error_status": None}, "billing_error", AuthenticationError),
        ({"api_error_status": 429}, None, RateLimitError),
        ({"api_error_status": None}, "rate_limit", RateLimitError),
        ({"api_error_status": 503}, None, BackendUnavailableError),
        ({"api_error_status": None}, "overloaded", BackendUnavailableError),
        ({"api_error_status": 400, "result": "Prompt is too long"}, None, ContextTooLargeError),
        ({"api_error_status": None}, "refusal", RefusalError),
        ({"api_error_status": None}, None, BackendError),
    ],
)
def test_failures_are_classified(
    changes: dict[str, Any], category: str | None, kind: type[BackendError]
) -> None:
    assert type(failure(outcome(**changes), category, "")) is kind


def test_turn_limit_and_silence_are_explained() -> None:
    limit = outcome(api_error_status=None, subtype="error_max_turns", result="")
    assert "turn limit" in str(failure(limit, None, ""))
    silent = failure(None, None, "segfault")
    assert isinstance(silent, BackendUnavailableError)
    assert "segfault" in str(silent)
    assert "no explanation" in str(failure(None, None, " "))
