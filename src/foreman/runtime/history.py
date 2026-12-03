"""Conversations kept so that a later attempt can continue where one stopped."""

import re
from pathlib import Path

from pydantic import ValidationError

from foreman.domain.base import DomainModel
from foreman.domain.conversation import (
    AssistantMessage,
    Conversation,
    Message,
    ToolMessage,
    UserMessage,
)
from foreman.security.redaction import Redactor

_SESSION_ID = re.compile(r"^[0-9a-f]{32}$")


class _Saved(DomainModel):
    backend_id: str
    model: str
    conversation: Conversation


class History:
    def __init__(self, folder: Path, redactor: Redactor) -> None:
        self._folder = folder
        self._redactor = redactor

    def _redacted(self, message: Message) -> Message:
        clean = self._redactor.redact_text
        match message:
            case UserMessage():
                return message.evolve(text=clean(message.text))
            case ToolMessage():
                return message.evolve(
                    results=tuple(r.evolve(content=clean(r.content)) for r in message.results)
                )
            case AssistantMessage():
                # "native" must go back byte for byte, so it is only kept for
                # replies in which the redactor finds nothing.
                words = clean(message.text)
                calls = tuple(
                    c.evolve(arguments=self._redactor.redact_value(c.arguments))
                    for c in message.tool_calls
                )
                changed = words != message.text or calls != message.tool_calls
                return message.evolve(
                    text=words, tool_calls=calls, native=None if changed else message.native
                )

    def save(self, session_id: str, backend_id: str, model: str, talk: Conversation) -> None:
        redacted = talk.evolve(messages=tuple(self._redacted(m) for m in talk.messages))
        saved = _Saved(backend_id=backend_id, model=model, conversation=redacted)
        self._folder.mkdir(parents=True, exist_ok=True)
        target = self._folder / f"{session_id}.json"
        partial = target.with_suffix(".tmp")
        partial.write_text(saved.model_dump_json(), encoding="utf-8")
        # Replacing is atomic: an interruption leaves the previous version whole.
        partial.replace(target)

    def load(self, session_id: str, backend_id: str, model: str) -> Conversation | None:
        """The saved conversation, if it can safely be continued with this model."""
        if not _SESSION_ID.match(session_id):
            return None
        try:
            saved = _Saved.model_validate_json((self._folder / f"{session_id}.json").read_bytes())
        except (OSError, ValidationError):
            return None
        # Reasoning and signatures are only meaningful to the model that made them.
        if (saved.backend_id, saved.model) != (backend_id, model):
            return None
        return saved.conversation
