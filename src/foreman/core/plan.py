"""Plans: the structured description of an objective's tasks.

You write them as TOML files today. Planning agents will produce the same
structure, so it is validated as untrusted input.
"""

import tomllib
from pathlib import Path
from typing import Self

from pydantic import Field, ValidationError, model_validator

from foreman.core.agents import AgentRegistry
from foreman.core.graph import validate_graph
from foreman.domain.base import (
    DomainModel,
    NonEmptyStr,
    ObjectiveId,
    PositiveInt,
    ProjectId,
    Slug,
    TaskId,
    new_id,
)
from foreman.domain.errors import PlanError
from foreman.domain.task import AcceptanceCheck, CommandCheck, ManualCheck, SummaryCheck, Task
from foreman.security.commands import classify

_MAX_PLAN_BYTES = 1_000_000


class CheckSpec(DomainModel):
    description: NonEmptyStr
    run: tuple[str, ...] | None = None
    manual: bool = False
    mentions: tuple[NonEmptyStr, ...] = ()
    plan: bool = False
    expected_exit_code: int = 0
    timeout_seconds: PositiveInt = 600

    @model_validator(mode="after")
    def _one_kind(self) -> Self:
        kinds = [self.run is not None, self.manual, bool(self.mentions) or self.plan]
        if sum(kinds) != 1:
            raise ValueError(
                "a check needs exactly one of 'run', 'manual = true', 'mentions' or 'plan = true'"
            )
        if self.run is not None and (not self.run or not self.run[0].strip()):
            raise ValueError("'run' must name a program")
        return self

    def build(self) -> AcceptanceCheck:
        if self.mentions or self.plan:
            return SummaryCheck(
                description=self.description, mentions=self.mentions, plan=self.plan
            )
        if self.run is None:
            return ManualCheck(description=self.description)
        return CommandCheck(
            description=self.description,
            argv=self.run,
            expected_exit_code=self.expected_exit_code,
            timeout_seconds=self.timeout_seconds,
        )


class TaskSpec(DomainModel):
    key: Slug
    """Name used by ``depends_on`` within this plan."""
    title: NonEmptyStr
    description: NonEmptyStr
    agent: Slug = "coding"
    writes: bool
    scope: tuple[str, ...] = ()
    depends_on: tuple[Slug, ...] = ()
    check: tuple[CheckSpec, ...] = Field(min_length=1)


class PlanSpec(DomainModel):
    objective: NonEmptyStr
    task: tuple[TaskSpec, ...] = Field(min_length=1, max_length=200)


def describe_problems(error: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(str(part) for part in item['loc']) or 'plan'}: {item['msg']}"
        for item in error.errors(include_input=False, include_url=False)
    )


def load_plan(path: Path) -> PlanSpec:
    try:
        if path.stat().st_size > _MAX_PLAN_BYTES:
            raise PlanError(f"{path} is too large to be a plan")
        data = tomllib.loads(path.read_text(encoding="utf-8-sig"))
    except OSError as error:
        raise PlanError(f"cannot read {path}: {error.strerror}") from error
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise PlanError(f"{path} is not valid TOML: {error}") from error
    try:
        return PlanSpec.model_validate(data)
    except ValidationError as error:
        raise PlanError(f"invalid plan {path}: {describe_problems(error)}") from None


def build_tasks(
    plan: PlanSpec,
    project_id: ProjectId,
    objective_id: ObjectiveId,
    max_attempts: int,
    agents: AgentRegistry,
) -> tuple[Task, ...]:
    """Turn a plan into tasks with real identifiers, rejecting inconsistent graphs
    and tasks that their agents are not allowed to do."""
    ids = {spec.key: TaskId(new_id("task")) for spec in plan.task}
    if len(ids) != len(plan.task):
        raise PlanError("two tasks have the same key")
    tasks = []
    for spec in plan.task:
        if unknown := [key for key in spec.depends_on if key not in ids]:
            raise PlanError(f"task '{spec.key}' depends on unknown key '{unknown[0]}'")
        for check in spec.check:
            if check.run and (verdict := classify(check.run)).forbidden:
                raise PlanError(
                    f"task '{spec.key}': a check may not run '{check.run[0]}': {verdict.reason}"
                )
        try:
            agents.check_task(spec.agent, writes=spec.writes, scope=spec.scope)
        except PlanError as error:
            raise PlanError(f"task '{spec.key}': {error}") from None
        try:
            tasks.append(
                Task(
                    id=ids[spec.key],
                    project_id=project_id,
                    objective_id=objective_id,
                    title=spec.title,
                    description=spec.description,
                    agent=spec.agent,
                    writes_files=spec.writes,
                    file_scope=spec.scope,
                    depends_on=tuple(ids[key] for key in spec.depends_on),
                    acceptance_checks=tuple(check.build() for check in spec.check),
                    max_attempts=max_attempts,
                )
            )
        except ValidationError as error:
            raise PlanError(f"task '{spec.key}': {describe_problems(error)}") from None
    validate_graph(tasks)
    return tuple(tasks)
