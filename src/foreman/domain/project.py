"""Projects, objectives and milestones."""

from datetime import date
from pathlib import PureWindowsPath

from pydantic import AwareDatetime, Field, field_validator

from foreman.domain.base import (
    DomainModel,
    MilestoneId,
    NonEmptyStr,
    ObjectiveId,
    ProjectId,
    Slug,
    new_id,
    utc_now,
)
from foreman.domain.safety import AutonomyLevel


class Project(DomainModel):
    id: ProjectId = Field(default_factory=lambda: ProjectId(new_id("proj")))
    name: NonEmptyStr
    root_path: str
    autonomy: AutonomyLevel = AutonomyLevel.SEMI_AUTONOMOUS
    enabled_backends: tuple[Slug, ...] = ()
    """Backends allowed to receive this project's content. Empty means none."""
    sandbox_image: str | None = None
    """Run this project's checks in a container of this image. ``None`` runs them here."""
    created_at: AwareDatetime = Field(default_factory=utc_now)

    @field_validator("root_path")
    @classmethod
    def _root_is_a_specific_local_folder(cls, value: str) -> str:
        path = PureWindowsPath(value)
        # A drive letter is required: this rejects relative and UNC (network) paths.
        if not (path.is_absolute() and len(path.drive) == 2 and path.drive.endswith(":")):
            raise ValueError("project root must be an absolute path on a local drive")
        if ".." in path.parts:
            raise ValueError("project root must not contain '..'")
        if len(path.parts) < 2:
            raise ValueError("a whole drive cannot be a project root")
        return str(path)


class Objective(DomainModel):
    id: ObjectiveId = Field(default_factory=lambda: ObjectiveId(new_id("obj")))
    project_id: ProjectId
    text: NonEmptyStr
    created_at: AwareDatetime = Field(default_factory=utc_now)


class Milestone(DomainModel):
    id: MilestoneId = Field(default_factory=lambda: MilestoneId(new_id("mile")))
    project_id: ProjectId
    title: NonEmptyStr
    due: date | None = None
