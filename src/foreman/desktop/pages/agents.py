"""Agents: who is available, what each may do, which engines it uses, and who is working."""

from foreman.desktop.context import Context, NeedsFirstError
from foreman.desktop.forms import Action, Check, FormDialog, Number, Text
from foreman.desktop.pages.base import Page
from foreman.desktop.widgets import fill, muted, selected_key, table
from foreman.domain.agent import AgentDefinition
from foreman.service.agents import AgentView


def _may_change(agent: AgentDefinition) -> str:
    if not agent.can_write:
        return "nothing (read-only)"
    return (
        ", ".join(agent.writable_paths) if agent.writable_paths else "anything in the task's scope"
    )


class AgentsPage(Page):
    key = "agents"
    advanced = True
    title = "Agents"
    summary = "The specialists, what each may change, and the engines each one uses."

    def __init__(self, ctx: Context) -> None:
        super().__init__(ctx)
        for button in (
            ctx.button("agents.reset", "Remove my changes", self._reset),
            ctx.button("agents.stop", "Stop its running tasks", self._stop),
            ctx.button("agents.edit", "Configure...", self._edit, primary=True),
        ):
            self.toolbar.addWidget(button)
        self.table = table(
            ["Agent", "What it does", "May change", "Engines, best first", "Source", "Working"],
            stretch=(1, 2),
        )
        self.body.addWidget(self.table, 1)
        self.problems = muted()
        self.body.addWidget(self.problems)
        self.body.addWidget(
            muted(
                "Engines for an agent come from your routing settings first, then from the agent's "
                "own choices, then from the default. 'Configure' sets the agent's own choices. "
                "Agents are tasks, not programs, so there is nothing to start: they work when "
                "tasks are run, and you can stop the ones that are running."
            )
        )
        self._views: dict[str, AgentView] = {}

    def refresh(self) -> None:
        views = self.app.agents.overview()
        self._views = {v.definition.name: v for v in views}
        fill(
            self.table,
            [
                (
                    v.definition.name,
                    [
                        v.definition.display_name + ("" if v.definition.enabled else " (off)"),
                        v.definition.description,
                        _may_change(v.definition),
                        ", ".join(v.engines),
                        v.source,
                        str(v.working_on) if v.working_on else "",
                    ],
                )
                for v in views
            ],
            first=True,
        )
        problems = self.app.agents.problems
        self.problems.setText(
            "Problems with your agent files (these were ignored):\n" + "\n".join(problems)
            if problems
            else ""
        )

    def _need_agent(self) -> AgentView:
        view = self._views.get(selected_key(self.table) or "")
        if view is None:
            raise NeedsFirstError("Select an agent first.")
        return view

    def _edit(self) -> None:
        view = self._need_agent()
        agent = view.definition
        engines = "\n".join(str(p) for p in agent.model_preferences)
        intro = f"{agent.display_name}: {agent.description}"
        if view.engines_from == "your routing settings":
            intro += (
                "\n\nYour routing settings currently decide this agent's engines, so changing "
                "its own choices will not change which engine it uses until you remove that "
                "routing entry."
            )
        dialog = FormDialog(
            f"Configure {agent.display_name}",
            [
                Check("enabled", "Available for new plans", agent.enabled),
                Text("extra", "Extra instructions", agent.extra_instructions, multiline=True),
                Text(
                    "engines",
                    "Its own engine choices, best first, one per line",
                    engines,
                    multiline=True,
                    placeholder="ollama:qwen3.5:4b",
                ),
                Number(
                    "turns", "Most steps per attempt (0 = the default)", agent.limits.max_turns or 0
                ),
            ],
            [Action("save", "Save", primary=True)],
            intro=intro,
        )
        if self.ctx.prompts.form(dialog) != "save":
            return
        self.app.agents.save_override(
            agent.name,
            enabled=bool(dialog.value("enabled")),
            extra_instructions=dialog.text("extra"),
            preferences=dialog.text("engines").splitlines(),
            max_turns=int(dialog.value("turns")),
        )
        self.refresh()

    def _stop(self) -> None:
        view = self._need_agent()
        stopped = self.app.stop_agent(view.definition.name)
        text = (
            f"Asked {len(stopped)} running task(s) to stop." if stopped else "Nothing is running."
        )
        self.ctx.prompts.info(view.definition.display_name, text)
        self.refresh()

    def _reset(self) -> None:
        view = self._need_agent()
        name = view.definition.display_name
        if self.ctx.prompts.confirm("Remove changes", f"Remove your changes to {name}?"):
            self.app.agents.reset(view.definition.name)
            self.refresh()
