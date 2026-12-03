"""Drafting plans with a model.

A draft is an ordinary read-only task for the project-manager agent: it can read the
project with the same limits as any agent, its reply is checked by Foreman, and a
reply that is not a usable plan goes back to it with the reasons. Nothing it proposes
runs until you have read the plan and loaded it.
"""

import platform
import re
import shutil
import tomllib
from pathlib import Path

from pydantic import ValidationError

from foreman.core.agents import AgentRegistry
from foreman.core.plan import CheckSpec, PlanSpec, TaskSpec, build_tasks, describe_problems
from foreman.domain.base import ObjectiveId, ProjectId
from foreman.domain.errors import PlanError
from foreman.security.commands import classify

PLANNER_AGENT = "project-manager"
DRAFT_TASK_KEY = "draft"
MAX_DRAFT_TASKS = 12
DRAFT_PREFIX = "Plan: "
_COMMON_TOOLS = (
    "py",
    "python",
    "python3",
    "uv",
    "pytest",
    "node",
    "npm",
    "git",
    "cargo",
    "go",
    "dotnet",
    "make",
)


def _fenced_blocks(reply: str) -> list[tuple[str, str]]:
    """Each fenced code block in ``reply`` as (language, text), in order."""
    blocks: list[tuple[str, str]] = []
    language: str | None = None
    lines: list[str] = []
    for line in reply.splitlines():
        stripped = line.strip()
        if not stripped.startswith("```"):
            if language is not None:
                lines.append(line)
        elif language is None:
            language = stripped[3:].strip().lower()
            lines = []
        else:
            blocks.append((language, "\n".join(lines)))
            language = None
    return blocks


def extract_plan_text(reply: str) -> str | None:
    """The plan in a model's reply: its last TOML block, else everything from ``objective =``."""
    plans = [
        text.strip()
        for language, text in _fenced_blocks(reply)
        if language in ("", "toml") and re.search(r"^objective\s*=", text, re.MULTILINE)
    ]
    if plans:
        return plans[-1] + "\n"
    start = re.search(r"^objective\s*=", reply, re.MULTILINE)
    return reply[start.start() :].strip() + "\n" if start else None


_GLOB = re.compile(r"[*?\[]")


def _folder_exists(repo: Path, entry: str) -> bool:
    """Does the entry exist, or the folder it would be created in?

    A pattern must name a folder that exists: over a missing folder it matches nothing.
    """
    try:
        if _GLOB.search(entry):
            literal = (
                _GLOB.split(entry, 1)[0].rsplit("/", 1)[0]
                if "/" in _GLOB.split(entry, 1)[0]
                else ""
            )
            return (repo / literal).exists()
        target = repo / entry.rstrip("/")
        return target.exists() or target.parent.exists()
    except OSError:
        return False


def _top_level(repo: Path) -> str:
    names = sorted(
        item.name + ("/" if item.is_dir() else "") for item in repo.iterdir() if item.name != ".git"
    )
    return ", ".join(names[:15]) + (" ..." if len(names) > 15 else "")


def _scope_problems(plan: PlanSpec, repo: Path) -> list[str]:
    """Tasks may only change things that exist, or that they or an earlier task can create."""
    problems = []
    for spec in plan.task:
        if not spec.writes:
            continue
        others = [e for other in plan.task if other is not spec for e in other.scope]
        for entry in spec.scope:
            clean = entry.replace("\\", "/").removeprefix("./")
            made_by_another = any(
                clean.startswith(o.replace("\\", "/").rstrip("/") + "/") for o in others
            )
            if clean and not made_by_another and not _folder_exists(repo, clean):
                problems.append(
                    f"Task '{spec.key}': '{entry}' is not in the project and neither is its "
                    f"folder. The project's top level has: {_top_level(repo)}"
                )
    return problems


def available_tools() -> list[str]:
    """Common programs that exist on this computer, so a plan can use real commands."""
    return [name for name in _COMMON_TOOLS if shutil.which(name)]


def _found_hint() -> str:
    found = available_tools()
    return f": {', '.join(found)}" if found else ""


def parse_draft(
    reply: str, agents: AgentRegistry, repo: Path | None = None
) -> tuple[PlanSpec | None, list[str]]:
    """The plan in ``reply`` and, if it is not usable, everything wrong with it.

    With ``repo``, the files tasks may change are checked against the project.
    """
    text = extract_plan_text(reply)
    if text is None:
        return None, [
            "There is no plan in your reply. Put one complete plan in a ```toml block "
            'starting with: objective = "..."'
        ]
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        return None, [f"The plan is not valid TOML: {error}"]
    try:
        plan = PlanSpec.model_validate(data)
    except ValidationError as error:
        return None, [f"The plan is not in Foreman's format: {describe_problems(error)}"]
    problems = []
    if len(plan.task) > MAX_DRAFT_TASKS:
        problems.append(f"Use at most {MAX_DRAFT_TASKS} tasks; this plan has {len(plan.task)}.")
    for spec in plan.task:
        if not spec.writes and all(check.run is not None for check in spec.check):
            problems.append(
                f"Task '{spec.key}' changes no files, so a command cannot judge it. Check it "
                "with manual = true or mentions = [...] (words its reply must contain)."
            )
        for check in spec.check:
            refused = classify(check.run).forbidden if check.run else False
            if check.run and not refused and shutil.which(check.run[0]) is None:
                problems.append(
                    f"Task '{spec.key}': the program '{check.run[0]}' was not found on this "
                    f"computer ({platform.system()}). Use a program that exists here"
                    + _found_hint()
                    + "."
                )
            if check.run and refused:
                problems.append(
                    f"Task '{spec.key}': a check may not run '{check.run[0]}'. Checks run the "
                    "project's own tests, linters or a short script, not shells or downloads."
                )
    if repo is not None:
        problems += _scope_problems(plan, repo)
    try:
        build_tasks(plan, ProjectId("proj_check"), ObjectiveId("obj_check"), 3, agents)
    except PlanError as error:
        problems.append(str(error))
    return (None, problems) if problems else (plan, [])


def plan_problems(reply: str, agents: AgentRegistry, repo: Path | None = None) -> list[str]:
    return parse_draft(reply, agents, repo)[1]


def _agent_lines(agents: AgentRegistry) -> str:
    lines = []
    for agent in agents.all():
        if not agent.enabled:
            continue
        change = (
            "read-only"
            if not agent.can_write
            else (
                "may change "
                + (", ".join(agent.writable_paths) if agent.writable_paths else "any file")
            )
        )
        lines.append(f"- {agent.name} ({change}): {agent.description}")
    return "\n".join(lines)


def planning_spec(goal: str, agents: AgentRegistry) -> PlanSpec:
    """The one-task plan whose result is a plan for ``goal``."""
    found = ", ".join(available_tools()) or "none of the usual ones"
    description = f"""\
Draft a plan for this goal:

{goal.strip()}

First read the project (its layout, configuration and tests) so that tasks name real files
and checks use real commands. Then reply with one complete plan in a single ```toml block
and nothing after it.

Format:
```toml
objective = "one sentence"

[[task]]
key = "short-name"            # lowercase letters, digits and dashes
title = "what this task delivers"
description = "what to do and how to tell it is done"
agent = "coding"
writes = true                 # false for analysis or review
scope = ["src/thing.py"]      # files or folders it may change; [] when writes = false
depends_on = ["other-key"]    # tasks that must be accepted first

[[task.check]]
description = "tests pass"
run = ["python", "-m", "pytest"]   # a command as a list of arguments
```

Rules:
- At most {MAX_DRAFT_TASKS} tasks, each with one clear outcome. Fewer is better.
- Every task needs at least one check. Prefer commands (tests, linter, type checker, or a
  short `python -c` script). Use `manual = true` only for what a command cannot show.
- A check may not run a shell or a download tool. Use only commands this project already has.
- A task may use only the agents below, and may change only what its agent may change.
- Put tests in their own task for the testing agent, after the code they test, and end with a
  review task for the reviewer.

- Analysis and review tasks (writes = false) change no files, so check them with
  `manual = true` or `mentions = ["word", ...]` (the reply must contain those words), not a command.
- Describe the wanted behaviour exactly, with an example input and the output it must give.
- Do not invent commands or options. Only use a test runner the project already uses (see its
  README and files); if there is none, check with a short script such as
  `["py", "-3.12", "-c", "from mod import f; assert f('A b') == 'a-b'"]`.

This computer: {platform.system()}. Programs found here: {found}.
A program that is not found will make your plan fail its check.

Agents:
{_agent_lines(agents)}
"""
    return PlanSpec(
        objective=f"{DRAFT_PREFIX}{goal.strip()}"[:200],
        task=(
            TaskSpec(
                key=DRAFT_TASK_KEY,
                title="Draft a plan",
                description=description,
                agent=PLANNER_AGENT,
                writes=False,
                check=(CheckSpec(description="the reply contains a usable plan", plan=True),),
            ),
        ),
    )
