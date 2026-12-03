"""A conversation with a model, in a form every provider adapter translates.

Providers may need parts of their own replies returned unchanged (reasoning
text, signatures). Those travel in ``AssistantMessage.native`` and are only ever
given back to the backend that produced them.
"""

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import Field, JsonValue

from foreman.domain.base import DomainModel, NonEmptyStr
from foreman.domain.run import Usage


class ToolSpec(DomainModel):
    name: NonEmptyStr
    description: NonEmptyStr
    parameters: dict[str, JsonValue]
    """A JSON Schema object describing the arguments."""


class ToolCall(DomainModel):
    id: NonEmptyStr
    name: str
    arguments: dict[str, JsonValue] = Field(default_factory=dict)
    problem: str | None = None
    """Why the call could not be understood; it is answered with this error."""


class ToolResult(DomainModel):
    call_id: NonEmptyStr
    name: str
    content: str
    is_error: bool = False


class UserMessage(DomainModel):
    kind: Literal["user"] = "user"
    text: NonEmptyStr


class AssistantMessage(DomainModel):
    kind: Literal["assistant"] = "assistant"
    text: str = ""
    tool_calls: tuple[ToolCall, ...] = ()
    native: JsonValue = None


class ToolMessage(DomainModel):
    """The results of every tool call in the preceding assistant message."""

    kind: Literal["tool"] = "tool"
    results: tuple[ToolResult, ...] = Field(min_length=1)


Message = Annotated[UserMessage | AssistantMessage | ToolMessage, Field(discriminator="kind")]


class Conversation(DomainModel):
    system: NonEmptyStr
    messages: tuple[Message, ...] = ()

    def adding(self, *messages: Message) -> "Conversation":
        return self.evolve(messages=(*self.messages, *messages))


class StopReason(StrEnum):
    END = "end"
    TOOL_USE = "tool_use"
    LENGTH = "length"
    """The reply was cut off."""
    REFUSAL = "refusal"


class ModelTurn(DomainModel):
    """One reply from a model."""

    message: AssistantMessage
    stop: StopReason
    usage: Usage = Usage()
