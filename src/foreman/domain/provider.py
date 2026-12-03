"""The contract for a model provider: it answers, Foreman acts.

Adapters raise subclasses of :class:`~foreman.domain.errors.BackendError`.
"""

from collections.abc import Sequence
from typing import Protocol

from foreman.domain.backend import ModelDescriptor
from foreman.domain.conversation import Conversation, ModelTurn, ToolSpec


class ModelProvider(Protocol):
    @property
    def backend_id(self) -> str: ...

    async def list_models(self) -> list[str]:
        """Model names the provider offers. Also proves it is reachable and signed in."""
        ...

    async def describe(self, model: str) -> ModelDescriptor:
        """What is known about a model. Unknown facts are left unset, never guessed."""
        ...

    async def complete(
        self, model: str, conversation: Conversation, tools: Sequence[ToolSpec]
    ) -> ModelTurn: ...
