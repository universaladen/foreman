"""Showing longer text, and offering to save it."""

from foreman.desktop.context import Context
from foreman.desktop.forms import Action, FormDialog
from foreman.service.reports import markdown


def show_text(ctx: Context, title: str, text: str) -> None:
    """Show text that cannot be changed."""
    dialog = FormDialog(
        title, actions=[Action("close", "Close", primary=True)], document=text, show_cancel=False
    )
    ctx.prompts.form(dialog)


def show_report(ctx: Context, objective: str | None) -> None:
    """The report on an objective, with the choice to save it as a file."""
    text = markdown(ctx.app.report(objective))
    dialog = FormDialog(
        "Report",
        actions=[Action("save", "Save as file...", primary=True)],
        document=text,
        intro="What was done, by whom, at what cost, and what needs you.",
    )
    if ctx.prompts.form(dialog) != "save":
        return
    path = ctx.prompts.save_file("Save report", "report.md", "Markdown (*.md)")
    if path is not None:
        path.write_text(text, encoding="utf-8")
        ctx.say(f"Report saved to {path}")
