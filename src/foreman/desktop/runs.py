"""Starting and stopping a run of tasks, which more than one page offers."""

from foreman.desktop.context import Context
from foreman.security.display import clean
from foreman.service.app import RunReport

RUN_LABEL = "Run tasks"


def summarize(report: RunReport) -> str:
    lines = []
    attempted = {task.id: task for task in report.attempted}
    if attempted:
        lines.append(f"{len(attempted)} task(s) were attempted. See Home for the results.")
    else:
        lines.append("No task was ready to run.")
    for backend, reason in report.paused.items():
        lines.append(f"Stopped using {backend}: {reason}")
    for task_id, reason in report.refused.items():
        lines.append(f"A task could not start ({task_id[:13]}): {reason}")
    for task_id, reason in report.waiting.items():
        lines.append(f"A task has no engine ({task_id[:13]}): {reason}")
    for project, backends in report.needs_consent:
        lines.append(
            f"Project '{project.name}' has not allowed {', '.join(backends)}. "
            "Allow it under Advanced, on the Projects screen."
        )
    return clean("\n".join(lines))


def run_tasks(ctx: Context, task_id: str | None = None) -> None:
    """Run every ready task, or one task, in the background."""
    if ctx.engine.busy(RUN_LABEL):
        ctx.prompts.info(RUN_LABEL, "Tasks are already being run. Stop that run first.")
        return
    ctx.run_async(
        RUN_LABEL,
        lambda: ctx.app.run(task_id),
        lambda report: ctx.prompts.info(RUN_LABEL, summarize(report)),
    )


def stop_run(ctx: Context) -> bool:
    """Stop the run in progress. Tasks being worked on are left for recovery, as with Ctrl+C."""
    stopped = False
    for job in list(ctx.engine.jobs.values()):
        if job.label == RUN_LABEL:
            job.cancel()
            stopped = True
    return stopped
