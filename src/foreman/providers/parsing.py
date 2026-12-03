"""Read untrusted values out of provider replies."""

import json
from typing import Any
from uuid import uuid4

from foreman.domain.conversation import ToolCall
from foreman.domain.errors import BackendUnavailableError


def mapping(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def items(value: object) -> list[Any]:
    return value if isinstance(value, list) else []


def text(value: object) -> str:
    return value if isinstance(value, str) else ""


def count(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def total(*values: object) -> int | None:
    known = [number for value in values if (number := count(value)) is not None]
    return sum(known) if known else None


def tool_call(call_id: object, name: object, arguments: object) -> ToolCall:
    """Build a call, keeping a malformed one so the model can be told what was wrong."""
    identifier = text(call_id) or f"call_{uuid4().hex}"
    problem = None
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments or "{}")
        except ValueError:
            problem = "the arguments were not valid JSON"
    if problem is None and not isinstance(arguments, dict):
        problem = "the arguments must be a JSON object"
    return ToolCall(
        id=identifier,
        name=text(name),
        arguments=arguments if problem is None else {},
        problem=problem,
    )


def unreadable(backend_id: str, what: str) -> BackendUnavailableError:
    return BackendUnavailableError(f"unexpected reply: {what}", backend_id=backend_id)
