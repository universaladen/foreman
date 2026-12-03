"""The tools offered to a model, checked against the task's policy before they run."""

from collections.abc import Callable
from dataclasses import dataclass

from pydantic import JsonValue

from foreman.domain.conversation import ToolCall, ToolResult, ToolSpec
from foreman.security.tool_policy import READ_ONLY_TOOLS, WRITING_TOOLS, ToolPolicy, decide
from foreman.tools.files import FileToolError, FileTools


def _object(required: tuple[str, ...], **properties: JsonValue) -> dict[str, JsonValue]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(required),
        "additionalProperties": False,
    }


def _string(description: str) -> dict[str, JsonValue]:
    return {"type": "string", "description": description}


_PATH = _string("Path relative to the project folder")

SPECS: dict[str, ToolSpec] = {
    spec.name: spec
    for spec in (
        ToolSpec(
            name="Read",
            description="Read a text file.",
            parameters=_object(
                ("file_path",),
                file_path=_PATH,
                offset={"type": "integer", "description": "First line, starting at 1"},
                limit={"type": "integer", "description": "How many lines"},
            ),
        ),
        ToolSpec(
            name="Write",
            description="Create a file, or replace its whole content.",
            parameters=_object(
                ("file_path", "content"), file_path=_PATH, content=_string("The full new content")
            ),
        ),
        ToolSpec(
            name="Edit",
            description="Replace exact text in a file. Read the file first.",
            parameters=_object(
                ("file_path", "old_string", "new_string"),
                file_path=_PATH,
                old_string=_string("Text to replace, copied exactly"),
                new_string=_string("Replacement text"),
                replace_all={"type": "boolean", "description": "Replace every occurrence"},
            ),
        ),
        ToolSpec(
            name="Glob",
            description="List files matching a pattern such as **/*.py.",
            parameters=_object(
                ("pattern",), pattern=_string("Glob pattern"), path=_string("Folder to search")
            ),
        ),
        ToolSpec(
            name="Grep",
            description="Find lines containing exact text (not a regular expression).",
            parameters=_object(
                ("pattern",), pattern=_string("Text to find"), path=_string("File or folder")
            ),
        ),
    )
}

_ARGUMENT_TYPES: dict[str, type] = {"string": str, "integer": int, "boolean": bool}


@dataclass(frozen=True)
class Performed:
    result: ToolResult
    refused: bool
    """The policy said no, as opposed to the operation failing."""
    target: str


def offered(writable: bool) -> tuple[ToolSpec, ...]:
    return tuple(SPECS[name] for name in (WRITING_TOOLS if writable else READ_ONLY_TOOLS))


def _validate(spec: ToolSpec, arguments: dict[str, JsonValue]) -> str | None:
    properties = spec.parameters["properties"]
    required = spec.parameters["required"]
    assert isinstance(properties, dict) and isinstance(required, list)  # noqa: S101 - built above
    if missing := [name for name in required if name not in arguments]:
        return f"missing argument: {missing[0]}"
    for name, value in arguments.items():
        schema = properties.get(name)
        if not isinstance(schema, dict):
            return f"unknown argument: {name}"
        expected = _ARGUMENT_TYPES[str(schema["type"])]
        # bool is a subtype of int in Python, but not in the schema.
        if not isinstance(value, expected) or (expected is int and isinstance(value, bool)):
            return f"{name} must be a {schema['type']}"
    return None


def perform(call: ToolCall, policy: ToolPolicy, files: FileTools) -> Performed:
    """Check and carry out one tool call. Never raises for anything the model did."""
    target = str(call.arguments.get("file_path") or call.arguments.get("pattern") or "")

    def answer(content: str, *, error: bool, refused: bool = False) -> Performed:
        result = ToolResult(call_id=call.id, name=call.name, content=content, is_error=error)
        return Performed(result, refused, target)

    allowed = {spec.name for spec in offered(policy.writable)}
    if call.name not in allowed:
        return answer(
            f"Refused: there is no tool '{call.name}'. Tools: {', '.join(sorted(allowed))}.",
            error=True,
            refused=True,
        )
    if call.problem:
        return answer(f"Error: {call.problem}.", error=True)
    if problem := _validate(SPECS[call.name], call.arguments):
        return answer(f"Error: {problem}.", error=True)
    try:
        decision = decide(policy, call.name, call.arguments)
        if not decision.allow:
            return answer(f"Refused: {decision.reason}.", error=True, refused=True)
        operations: dict[str, Callable[..., str]] = {
            "Read": files.read,
            "Write": files.write,
            "Edit": files.edit,
            "Glob": files.glob,
            "Grep": files.grep,
        }
        return answer(operations[call.name](**call.arguments), error=False)
    except FileToolError as error:
        return answer(f"Error: {error}.", error=True)
    except (OSError, ValueError) as error:
        return answer(f"Error: the operation failed ({type(error).__name__}).", error=True)
