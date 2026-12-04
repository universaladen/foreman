"""A plan written out so a person can read it, commands included."""

from foreman.core.plan import PlanSpec
from foreman.security.display import clean

PLAN_WARNING = (
    "A model wrote this plan. Read it, especially the commands: they will run on this "
    "computer, with your rights, when each task's work is checked."
)


def plan_text(plan: PlanSpec) -> str:
    lines = [f"Objective: {plan.objective}", ""]
    for task in plan.task:
        access = f"may change {', '.join(task.scope)}" if task.writes else "read-only"
        lines.append(f"{task.key}: {task.title}  [{task.agent}, {access}]")
        if task.depends_on:
            lines.append(f"    after: {', '.join(task.depends_on)}")
        for check in task.check:
            if check.mentions:
                how = f"the reply must mention {list(check.mentions)}"
            elif check.plan:
                how = "the reply must contain a valid plan"
            elif check.run is None:
                how = "you confirm"
            else:
                how = f"RUNS {' '.join(check.run)}"
            lines.append(f"    check: {check.description} ({how})")
        lines.append("")
    return clean("\n".join(lines)).rstrip() + "\n"
