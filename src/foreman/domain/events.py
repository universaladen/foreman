"""Events: the record of what happened, and the feed the interface subscribes to."""

from typing import Annotated

from pydantic import AwareDatetime, Field, JsonValue, StringConstraints

from foreman.domain.base import DomainModel, EventId, ProjectId, RunId, TaskId, new_id, utc_now

EventType = Annotated[str, StringConstraints(pattern=r"^[a-z_]+(\.[a-z_]+)+$")]
"""Dotted name such as ``task.status_changed``. Open so plugins can add types."""


class Event(DomainModel):
    """An append-only record.

    The record cannot be reassigned, but ``payload`` is an ordinary dictionary:
    producers must not change it after publishing.
    """

    id: EventId = Field(default_factory=lambda: EventId(new_id("evt")))
    type: EventType
    occurred_at: AwareDatetime = Field(default_factory=utc_now)
    project_id: ProjectId | None = None
    task_id: TaskId | None = None
    run_id: RunId | None = None
    payload: dict[str, JsonValue] = Field(default_factory=dict)
