"""Read Claude Code's ``stream-json`` output.

Each line is one JSON object. Unknown kinds are ignored so that a newer Claude
Code does not break a run; the fields Foreman relies on are covered by tests
against the installed program.
"""

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

from foreman.domain.errors import (
    AuthenticationError,
    BackendError,
    BackendUnavailableError,
    ContextTooLargeError,
    RateLimitError,
    RefusalError,
)
from foreman.domain.run import Usage
from foreman.providers.claude_code import BACKEND_ID

_SIGN_IN_ERRORS = frozenset(
    {"authentication_failed", "oauth_org_not_allowed", "account_on_hold", "billing_error"}
)
_OUTAGE_ERRORS = frozenset({"overloaded", "server_error"})


@dataclass(frozen=True)
class Init:
    session_id: str
    model: str | None
    api_key_source: str | None
    served_by_anthropic: bool | None
    permission_mode: str | None
    tools: tuple[str, ...]
    mcp_servers: tuple[str, ...]


@dataclass(frozen=True)
class Text:
    text: str


@dataclass(frozen=True)
class ToolUse:
    name: str
    target: str
    """The file, path or pattern the tool was pointed at."""


@dataclass(frozen=True)
class ErrorNotice:
    """The error category attached to a model reply, for example ``rate_limit``."""

    category: str


@dataclass(frozen=True)
class Retry:
    attempt: int
    category: str


@dataclass(frozen=True)
class Outcome:
    subtype: str
    is_error: bool
    message: str
    api_status: int | None
    api_code: str | None
    turns: int
    usage: Usage
    denied: tuple[ToolUse, ...] = field(default=())


Message = Init | Text | ToolUse | ErrorNotice | Retry | Outcome


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _count(value: object) -> int | None:
    return value if isinstance(value, int) and value >= 0 else None


def _tool_use(name: object, tool_input: object) -> ToolUse:
    values: Mapping[str, Any] = tool_input if isinstance(tool_input, dict) else {}
    target = values.get("file_path") or values.get("path") or values.get("pattern")
    return ToolUse(_text(name), _text(target))


def _usage(result: Mapping[str, Any]) -> Usage:
    reported = result.get("usage")
    tokens: Mapping[str, Any] = reported if isinstance(reported, dict) else {}
    inputs = [
        _count(tokens.get(name))
        for name in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
    ]
    known = [value for value in inputs if value is not None]
    cost = None
    if isinstance(raw := result.get("total_cost_usd"), int | float) and raw >= 0:
        try:
            cost = Decimal(str(raw))
        except InvalidOperation:
            cost = None
    return Usage(
        input_tokens=sum(known) if known else None,
        output_tokens=_count(tokens.get("output_tokens")),
        estimated_cost_usd=cost,
    )


def _outcome(data: Mapping[str, Any]) -> Outcome:
    errors = data.get("errors")
    message = _text(data.get("result"))
    if not message and isinstance(errors, list):
        message = "; ".join(_text(item) for item in errors)
    status = data.get("api_error_status")
    denials = data.get("permission_denials")
    return Outcome(
        subtype=_text(data.get("subtype")),
        is_error=bool(data.get("is_error", True)),
        message=message,
        api_status=status if isinstance(status, int) else None,
        api_code=_text(data.get("api_error_code")) or None,
        turns=_count(data.get("num_turns")) or 0,
        usage=_usage(data),
        denied=tuple(
            _tool_use(item.get("tool_name"), item.get("tool_input"))
            for item in (denials if isinstance(denials, list) else [])
            if isinstance(item, dict)
        ),
    )


def parse_line(line: str) -> list[Message]:
    try:
        data = json.loads(line)
    except ValueError:
        return []
    if not isinstance(data, dict):
        return []
    kind, subtype = data.get("type"), data.get("subtype")

    if kind == "system" and subtype == "init":
        served = data.get("served_by_anthropic")
        servers = data.get("mcp_servers")
        tools = data.get("tools")
        return [
            Init(
                session_id=_text(data.get("session_id")),
                model=_text(data.get("model")) or None,
                api_key_source=_text(data.get("apiKeySource")) or None,
                served_by_anthropic=served if isinstance(served, bool) else None,
                permission_mode=_text(data.get("permissionMode")) or None,
                tools=tuple(_text(t) for t in tools) if isinstance(tools, list) else (),
                mcp_servers=tuple(str(s) for s in servers) if isinstance(servers, list) else (),
            )
        ]
    if kind == "system" and subtype == "api_retry":
        return [Retry(_count(data.get("attempt")) or 0, _text(data.get("error")))]
    if kind == "result":
        return [_outcome(data)]
    if kind != "assistant":
        return []

    found: list[Message] = []
    body = data.get("message")
    content = body.get("content") if isinstance(body, dict) else None
    for block in content if isinstance(content, list) else []:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "text":
            found.append(Text(_text(block.get("text"))))
        elif block.get("type") == "tool_use":
            found.append(_tool_use(block.get("name"), block.get("input")))
    if category := _text(data.get("error")):
        found.append(ErrorNotice(category))
    return found


def failure(outcome: Outcome | None, category: str | None, stderr: str) -> BackendError:
    """Explain an unsuccessful run as the error type that drives retry decisions."""
    if outcome is None:
        detail = stderr.strip()[-500:] or "no explanation"
        return BackendUnavailableError(
            f"Claude Code stopped without a result: {detail}", backend_id=BACKEND_ID
        )
    message = outcome.message.strip() or stderr.strip()[-500:] or outcome.subtype
    status = outcome.api_status
    kind: type[BackendError] = BackendError
    if category in _SIGN_IN_ERRORS or status in (401, 402, 403):
        kind = AuthenticationError
    elif category == "rate_limit" or status == 429:
        kind = RateLimitError
    elif category in _OUTAGE_ERRORS or (status is not None and status >= 500):
        kind = BackendUnavailableError
    elif "prompt is too long" in message.lower() or outcome.api_code == "context_length_exceeded":
        kind = ContextTooLargeError
    elif category == "refusal":
        kind = RefusalError
    elif outcome.subtype == "error_max_turns":
        message = f"reached the turn limit before finishing ({message})"
    return kind(message, backend_id=BACKEND_ID)
