from pathlib import Path

import pytest
from pydantic import ValidationError

from foreman.agents.loader import load_agents
from foreman.core.agents import AgentRegistry
from foreman.core.plan import CheckSpec
from foreman.core.planning import (
    MAX_DRAFT_TASKS,
    PLANNER_AGENT,
    extract_plan_text,
    parse_draft,
    plan_problems,
    planning_spec,
)
from foreman.domain.task import SummaryCheck

GOOD = """\
objective = "Raise the value"

[[task]]
key = "raise"
title = "Raise the value"
description = "Set VALUE to 2"
agent = "coding"
writes = true
scope = ["app.py"]

[[task.check]]
description = "value is 2"
run = ["python", "-c", "import app; assert app.VALUE == 2"]
"""


MISSING: set[str] = set()


@pytest.fixture(autouse=True)
def programs(monkeypatch: pytest.MonkeyPatch) -> set[str]:
    """Every program exists except those in ``MISSING``, whatever this PC has."""
    MISSING.clear()
    monkeypatch.setattr(
        "foreman.core.planning.shutil.which", lambda name: None if name in MISSING else name
    )
    return MISSING


@pytest.fixture
def agents() -> AgentRegistry:
    return AgentRegistry(load_agents().definitions)


def fenced(text: str, tag: str = "toml") -> str:
    return f"Here is the plan.\n\n```{tag}\n{text}```\n"


# Finding the plan in a reply


@pytest.mark.parametrize("tag", ["toml", "TOML", ""])
def test_a_fenced_block_is_found(tag: str) -> None:
    assert extract_plan_text(fenced(GOOD, tag)) == GOOD


def test_the_last_plan_block_wins_and_other_blocks_are_ignored() -> None:
    first = GOOD.replace("Raise the value", "Old")
    reply = f"```python\nprint(1)\n```\n{fenced(first)}\nOn reflection:\n{fenced(GOOD)}"
    assert extract_plan_text(reply) == GOOD


def test_an_unfenced_plan_is_found_from_its_first_line() -> None:
    assert extract_plan_text("Sure!\n\n" + GOOD) == GOOD


def test_a_reply_with_no_plan_has_none() -> None:
    assert extract_plan_text("I would start by reading the code.") is None


# Judging it


def test_a_good_plan_is_accepted(agents: AgentRegistry) -> None:
    plan, problems = parse_draft(fenced(GOOD), agents)
    assert problems == [] and plan is not None
    assert plan.task[0].key == "raise"


def test_no_plan_says_how_to_give_one(agents: AgentRegistry) -> None:
    (problem,) = plan_problems("Just some thoughts.", agents)
    assert "```toml" in problem and 'objective = "..."' in problem


def test_bad_toml_is_reported(agents: AgentRegistry) -> None:
    (problem,) = plan_problems(fenced('objective = "x"\n[[task]\nkey ='), agents)
    assert "not valid TOML" in problem


def test_a_plan_in_the_wrong_shape_names_what_is_missing(agents: AgentRegistry) -> None:
    (problem,) = plan_problems(fenced('objective = "x"\n[[task]]\nkey = "a"\n'), agents)
    assert "not in Foreman's format" in problem and "title" in problem


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ('agent = "coding"', 'agent = "wizard"'),
        ('agent = "coding"', 'agent = "reviewer"'),
        ("depends_on", "depends_on"),
    ],
)
def test_a_plan_the_agents_cannot_carry_out_is_refused(
    agents: AgentRegistry, change: str, expected: str
) -> None:
    text = GOOD.replace(change, expected)
    if expected == "depends_on":
        text = GOOD.replace('scope = ["app.py"]', 'scope = ["app.py"]\ndepends_on = ["ghost"]')
    problems = plan_problems(fenced(text), agents)
    assert problems and all(p.startswith("task 'raise'") for p in problems)


def test_a_dependency_cycle_is_refused(agents: AgentRegistry) -> None:
    second = GOOD.replace('key = "raise"', 'key = "other"').replace(
        'scope = ["app.py"]', 'scope = ["app.py"]\ndepends_on = ["raise"]'
    )
    first = GOOD.replace('scope = ["app.py"]', 'scope = ["app.py"]\ndepends_on = ["other"]')
    plan_text = first + "\n" + second.split("\n", 2)[2]
    assert plan_problems(fenced(plan_text), agents)


def test_too_many_tasks_are_refused(agents: AgentRegistry) -> None:
    body = GOOD.split("\n", 2)[2]
    many = 'objective = "x"\n\n' + "\n".join(
        body.replace('key = "raise"', f'key = "t{n}"') for n in range(MAX_DRAFT_TASKS + 1)
    )
    assert any("at most" in p for p in plan_problems(fenced(many), agents))


@pytest.mark.parametrize(
    "program",
    [
        "cmd",
        "CMD.EXE",
        "powershell",
        "C:/Windows/System32/pwsh.exe",
        "bash",
        "curl",
        "C:" + chr(92) * 2 + "Win" + chr(92) * 2 + "cmd.exe",
    ],
)
def test_checks_may_not_run_shells_or_downloaders(agents: AgentRegistry, program: str) -> None:
    text = GOOD.replace('run = ["python"', f'run = ["{program}"')
    problems = plan_problems(fenced(text), agents)
    assert any("may not run" in p for p in problems)


def test_ordinary_programs_are_allowed(agents: AgentRegistry) -> None:
    for program in ("py", "pytest", "uv", "node", "npm", "cargo", "sc-tools", "shell-check"):
        assert (
            plan_problems(fenced(GOOD.replace('run = ["python"', f'run = ["{program}"')), agents)
            == []
        )


# The drafting task


def test_the_drafting_task_is_a_read_only_task_for_the_project_manager(
    agents: AgentRegistry,
) -> None:
    spec = planning_spec("  Add a login page  ", agents)
    (task,) = spec.task
    assert spec.objective == "Plan: Add a login page"
    assert (task.agent, task.writes, task.scope) == (PLANNER_AGENT, False, ())
    (check,) = task.check
    built = check.build()
    assert check.plan and isinstance(built, SummaryCheck) and built.plan
    assert "Add a login page" in task.description
    for name in ("coding", "testing", "reviewer"):
        assert f"- {name} (" in task.description
    assert "- reviewer (read-only)" in task.description


def test_the_example_in_the_instructions_is_itself_a_valid_plan(agents: AgentRegistry) -> None:
    description = planning_spec("x", agents).task[0].description
    example = description.split("```toml\n")[1].split("```")[0]
    # Its placeholder scope and dependency are examples; the format must still parse.
    assert extract_plan_text(fenced(example)) is not None


# Checks


def test_a_summary_check_needs_something_to_look_for() -> None:
    with pytest.raises(ValidationError, match="'mentions' or 'plan'"):
        SummaryCheck(description="x")
    assert SummaryCheck(description="x", plan=True).plan


def test_a_plan_check_in_a_plan_file_stands_alone() -> None:
    assert CheckSpec(description="x", plan=True).build().kind == "summary"
    with pytest.raises(ValidationError, match="exactly one"):
        CheckSpec(description="x", plan=True, manual=True)


# Programs that do not exist here


def test_a_check_program_that_is_not_installed_is_refused_with_what_is_available(
    agents: AgentRegistry, programs: set[str]
) -> None:
    programs.update({"grep", "pytest", "node"})
    text = GOOD.replace('run = ["python"', 'run = ["grep"')
    (problem,) = plan_problems(fenced(text), agents)
    assert "'grep' was not found on this computer" in problem
    assert "python" in problem and "pytest" not in problem.split("Use a program")[1]


def test_the_planner_is_told_what_this_computer_has(
    agents: AgentRegistry, programs: set[str]
) -> None:
    programs.update({"node", "cargo"})
    description = planning_spec("x", agents).task[0].description
    assert "Programs found here:" in description
    found = description.split("Programs found here: ")[1].split(".")[0]
    assert "python" in found and "node" not in found and "cargo" not in found
    assert "review tasks (writes = false)" in description


# Files the plan says tasks may change


@pytest.fixture
def project(tmp_path: Path) -> Path:
    (tmp_path / "text_utils.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "mod.py").write_text("y = 2\n", encoding="utf-8")
    (tmp_path / ".git").mkdir()
    return tmp_path


def with_scope(*entries: str) -> str:
    quoted = ", ".join(f'"{entry}"' for entry in entries)
    return GOOD.replace('scope = ["app.py"]', f"scope = [{quoted}]")


@pytest.mark.parametrize(
    "scope",
    [
        ["text_utils.py"],  # exists
        ["brand_new.py"],  # created next to what is there
        ["pkg/new.py"],  # created in a folder that exists
        ["pkg/"],
        ["pkg/**/*.py"],
        ["*.md"],
    ],
)
def test_scopes_that_exist_or_can_be_created_are_accepted(
    agents: AgentRegistry, project: Path, scope: list[str]
) -> None:
    assert plan_problems(fenced(with_scope(*scope)), agents, project) == []


@pytest.mark.parametrize(
    "scope",
    [["src/text_utils.py"], ["tests/test_a.py"], ["nope/deeper/x.py"], ["nope/**/*.py"]],
)
def test_scopes_in_folders_that_do_not_exist_are_refused_with_what_does(
    agents: AgentRegistry, project: Path, scope: list[str]
) -> None:
    (problem,) = plan_problems(fenced(with_scope(*scope)), agents, project)
    assert f"'{scope[0]}' is not in the project" in problem
    assert "text_utils.py" in problem and "pkg/" in problem and ".git" not in problem


def test_an_earlier_task_may_create_the_folder_a_later_one_uses(
    agents: AgentRegistry, project: Path
) -> None:
    body = GOOD.split("\n", 2)[2]
    first = body.replace('scope = ["app.py"]', 'scope = ["newdir/"]')
    second = body.replace('key = "raise"', 'key = "after"').replace(
        'scope = ["app.py"]', 'scope = ["newdir/x.py"]\ndepends_on = ["raise"]'
    )
    plan = 'objective = "x"\n\n' + first + "\n" + second
    assert plan_problems(fenced(plan), agents, project) == []
    alone = 'objective = "x"\n\n' + second.replace('\ndepends_on = ["raise"]', "")
    assert plan_problems(fenced(alone), agents, project)


def test_read_only_tasks_have_no_files_to_check(agents: AgentRegistry, project: Path) -> None:
    text = GOOD.replace("writes = true", "writes = false").replace(
        'scope = ["app.py"]', "scope = []"
    )
    text = text.replace('agent = "coding"', 'agent = "reviewer"')
    text = text.replace(
        'run = ["python", "-c", "import app; assert app.VALUE == 2"]', "manual = true"
    )
    assert plan_problems(fenced(text), agents, project) == []


def test_without_a_project_folder_scopes_are_not_checked(agents: AgentRegistry) -> None:
    assert plan_problems(fenced(with_scope("anything/at/all.py")), agents) == []


def test_paths_that_wander_are_refused_by_the_ordinary_rules(
    agents: AgentRegistry, project: Path
) -> None:
    problems = plan_problems(fenced(with_scope("./text_utils.py")), agents, project)
    assert any("empty, '.' or '..' segment" in p for p in problems)


def test_a_task_that_changes_nothing_cannot_be_checked_by_a_command_alone(
    agents: AgentRegistry,
) -> None:
    text = GOOD.replace("writes = true", "writes = false").replace(
        'scope = ["app.py"]', "scope = []"
    )
    text = text.replace('agent = "coding"', 'agent = "reviewer"')
    (problem,) = plan_problems(fenced(text), agents)
    assert "Task 'raise' changes no files" in problem
    assert "manual = true or mentions" in problem
    check = 'run = ["python", "-c", "import app; assert app.VALUE == 2"]'
    assert plan_problems(fenced(text.replace(check, 'mentions = ["Verdict"]')), agents) == []
