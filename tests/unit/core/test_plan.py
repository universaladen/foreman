from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from foreman.agents.loader import load_agents
from foreman.core.agents import AgentRegistry
from foreman.core.graph import promotions, validate_graph
from foreman.core.plan import PlanSpec, build_tasks, load_plan
from foreman.domain.base import ObjectiveId, ProjectId, TaskId
from foreman.domain.errors import PlanError
from foreman.domain.task import CommandCheck, ManualCheck, Task, TaskStatus

PROJECT, OBJECTIVE = ProjectId("proj_1"), ObjectiveId("obj_1")
REGISTRY = AgentRegistry(load_agents().definitions)

PLAN = """
objective = "Add login"

[[task]]
key = "design"
title = "Design"
description = "Decide how"
agent = "architect"
writes = false
check = [{ description = "you agree", manual = true }]

[[task]]
key = "build"
title = "Build"
description = "Implement it"
writes = true
scope = ["src/"]
depends_on = ["design"]

[[task.check]]
description = "tests pass"
run = ["python", "-m", "pytest"]
timeout_seconds = 30
"""


def spec(key: str, *depends_on: str, **overrides: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "key": key,
        "title": key,
        "description": key,
        "writes": False,
        "depends_on": list(depends_on),
        "check": [{"description": "ok", "manual": True}],
    }
    return {**fields, **overrides}


def build(*specs: dict[str, Any]) -> tuple[Task, ...]:
    plan = PlanSpec.model_validate({"objective": "o", "task": list(specs)})
    return build_tasks(plan, PROJECT, OBJECTIVE, 3, REGISTRY)


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "plan.toml"
    path.write_text(text, encoding="utf-8")
    return path


def test_plan_file_becomes_connected_tasks(tmp_path: Path) -> None:
    design, implement = build_tasks(
        load_plan(write(tmp_path, PLAN)), PROJECT, OBJECTIVE, 5, REGISTRY
    )
    assert (design.agent, implement.agent) == ("architect", "coding")
    assert implement.depends_on == (design.id,)
    assert implement.max_attempts == 5
    assert isinstance(design.acceptance_checks[0], ManualCheck)
    command = implement.acceptance_checks[0]
    assert isinstance(command, CommandCheck)
    assert (command.argv, command.timeout_seconds) == (("python", "-m", "pytest"), 30)


@pytest.mark.parametrize(
    "check",
    [
        {"description": "neither"},
        {"description": "both", "manual": True, "run": ["x"]},
        {"description": "empty", "run": []},
        {"description": "blank", "run": [" "]},
    ],
)
def test_check_must_be_exactly_one_kind(check: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        build(spec("a", check=[check]))


@pytest.mark.parametrize(
    ("specs", "message"),
    [
        ((spec("a"), spec("a")), "same key"),
        ((spec("a", "ghost"),), "unknown key 'ghost'"),
        ((spec("a", "b"), spec("b", "a")), "circle"),
        ((spec("a", "a"),), "itself"),
        ((spec("a", writes=True),), "file scope"),
        ((spec("a", writes=True, scope=["../x"]),), r"segment"),
    ],
)
def test_inconsistent_plans_are_rejected(specs: tuple[dict[str, Any], ...], message: str) -> None:
    with pytest.raises(PlanError, match=message):
        build(*specs)


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("objective = ", "not valid TOML"),
        ("objective = 'x'", "task"),
        ("objective = 'x'\nsurprise = 1\n", "surprise"),
    ],
)
def test_bad_plan_files_are_explained(tmp_path: Path, text: str, message: str) -> None:
    with pytest.raises(PlanError, match=message):
        load_plan(write(tmp_path, text))


def test_missing_oversized_or_binary_plan_is_reported(tmp_path: Path) -> None:
    with pytest.raises(PlanError, match="cannot read"):
        load_plan(tmp_path / "none.toml")
    with pytest.raises(PlanError, match="too large"):
        load_plan(write(tmp_path, "#" * 1_000_001))
    (tmp_path / "bin.toml").write_bytes(b"\xff\xfe")
    with pytest.raises(PlanError, match="not valid TOML"):
        load_plan(tmp_path / "bin.toml")


def test_the_documented_example_plan_is_valid() -> None:
    example = Path(__file__).parents[3] / "examples" / "plan.toml"
    design, implement = build_tasks(load_plan(example), PROJECT, OBJECTIVE, 3, REGISTRY)
    assert not design.writes_files
    assert implement.depends_on == (design.id,)


def test_graph_rejects_duplicates_and_strangers() -> None:
    (task,) = build(spec("a"))
    with pytest.raises(PlanError, match="share an id"):
        validate_graph([task, task])
    with pytest.raises(PlanError, match="unknown task"):
        validate_graph([task.evolve(depends_on=(TaskId("task_x"),))])


def test_dependencies_decide_readiness() -> None:
    first, second, third = build(spec("a"), spec("b", "a"), spec("c", "b"))
    assert [t.id for t in promotions([first, second, third])] == [first.id]

    done = first.evolve(status=TaskStatus.DONE)
    (ready,) = promotions([done, second, third])
    assert (ready.id, ready.status) == (second.id, TaskStatus.READY)

    cancelled = first.evolve(status=TaskStatus.CANCELLED)
    (blocked,) = promotions([cancelled, second, third])
    assert (blocked.id, blocked.status) == (second.id, TaskStatus.BLOCKED)
    assert "was cancelled" in blocked.status_detail


def test_a_task_waits_while_its_dependency_is_only_blocked() -> None:
    first, second = build(spec("a"), spec("b", "a"))
    assert promotions([first.evolve(status=TaskStatus.BLOCKED), second]) == []
