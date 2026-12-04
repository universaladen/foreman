"""The questions a task puts to the person, asked the same way on every screen."""

from collections.abc import Callable

from foreman.desktop.context import Context
from foreman.desktop.forms import Action, Check, FormDialog, Text
from foreman.domain.safety import ActionKind, Approval
from foreman.service.app import TaskDetail


def request_lines(requests: list[Approval]) -> list[str]:
    lines = []
    for item in requests:
        warning = " **(installs packages)**" if item.action is ActionKind.DEPENDENCY_INSTALL else ""
        lines.append(f"- {item.summary}{warning}")
    return lines


def approve(
    ctx: Context, task_id: str, *, always_ask: bool = True, label: str = "Approve"
) -> TaskDetail | None:
    """Record an approval. ``None`` if the person backed out.

    Flagged changes are always asked about. ``always_ask=False`` skips the
    question otherwise, for a button that already says what it does.
    """
    detail = ctx.app.task_detail(task_id)
    diff = detail.evidence.diff if detail.evidence else None
    flagged = bool(diff and diff.flagged_paths)
    flagged = flagged or bool(detail.task.writes_files and diff and not diff.changed_paths)
    accept = False
    if always_ask or flagged:
        notes = [f"Approve '{detail.task.title}'? The work joins the objective's branch."]
        if detail.blockers:
            notes.append("Still needed first: " + "; ".join(detail.blockers))
        if diff and diff.flagged_paths:
            notes.append("FLAGGED: " + ", ".join(diff.flagged_paths))
        fields = [Check("accept_flagged", "I have read the flagged items and accept them")]
        dialog = FormDialog(
            "Approve work",
            fields if flagged else (),
            [Action("approve", label, primary=True)],
            intro="\n\n".join(notes),
        )
        if ctx.prompts.form(dialog) != "approve":
            return None
        accept = bool(dialog.value("accept_flagged")) if flagged else False
    result = ctx.app.review_task(task_id, approved=True, accept_flagged=accept)
    if result.blockers:
        ctx.prompts.info("Not finished yet", "Still needed: " + "; ".join(result.blockers))
    return result


def send_back(ctx: Context, task_id: str) -> bool:
    """Reject work with a note, so the agent tries again."""
    dialog = FormDialog(
        "Send back with a note",
        [Text("findings", "What is wrong", multiline=True)],
        [Action("reject", "Send back", primary=True)],
        intro="The agent is told this and tries again.",
    )
    if ctx.prompts.form(dialog) != "reject":
        return False
    ctx.app.review_task(task_id, approved=False, findings=(dialog.text("findings"),))
    return True


def allow(ctx: Context, task_id: str, after: Callable[[], object]) -> None:
    """Show the commands a task is waiting to run, and run its checks if allowed."""
    requests = ctx.app.requests_for(task_id)
    dialog = FormDialog(
        "Allow commands",
        actions=[Action("allow", "Allow these commands", primary=True)],
        intro="These run with your rights (or in the project's sandbox) when the task is "
        "checked. Allowing one lets this project run that exact command from now on, "
        "unless you work in supervised mode.",
        document=chr(10).join(line.replace("**", "") for line in request_lines(requests)),
    )
    if ctx.prompts.form(dialog) != "allow":
        return
    ctx.run_async("Run checks", lambda: ctx.app.allow_task(task_id), lambda _detail: after())
