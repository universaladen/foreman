"""Adding accepted work to the person's own branch, from whichever screen asked."""

from foreman.desktop.context import Context


def add(ctx: Context, objective_id: str) -> None:
    """Add the work and say what happened. A refusal is raised as an error."""
    added = ctx.app.delivery.add_to_project(objective_id)
    ctx.say(f"Added to your branch {added.branch}")
    if added.combined:
        ctx.prompts.info(
            "Added to your project",
            f"Your branch {added.branch} had new commits, so the two were merged. "
            "The combination has not been tested; run your own checks.",
        )
