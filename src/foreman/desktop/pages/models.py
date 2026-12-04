"""Models: providers, their keys, which models they offer, and which agents use them."""

from PySide6.QtWidgets import QHBoxLayout

from foreman.desktop import viewers
from foreman.desktop.context import Context, NeedsFirstError
from foreman.desktop.forms import Action, Check, Choice, FormDialog, Text
from foreman.desktop.pages.base import Page
from foreman.desktop.widgets import fill, muted, selected_key, table
from foreman.domain.backend import HealthState, HealthStatus
from foreman.security.display import clean

CLAUDE_CODE = "claude-code"

_STATE = {
    HealthState.HEALTHY: "Ready",
    HealthState.UNAUTHENTICATED: "Needs a key or sign-in",
    HealthState.UNREACHABLE: "Cannot be reached",
    HealthState.RATE_LIMITED: "At its usage limit",
    HealthState.NOT_INSTALLED: "Not installed",
}


class ModelsPage(Page):
    key = "models"
    advanced = True
    title = "Models"
    summary = "The services that run models, how you sign in, and which agents use them."

    def __init__(self, ctx: Context) -> None:
        super().__init__(ctx)
        self.table = table(["Provider", "Type", "Address", "Sign-in"], stretch=2)
        self.body.addWidget(self.table, 1)
        row = QHBoxLayout()
        row.setSpacing(8)
        for button in (
            ctx.button("models.add", "Add provider...", self._add),
            ctx.button("models.remove", "Remove provider", self._remove),
        ):
            row.addWidget(button)
        row.addStretch(1)
        for button in (
            ctx.button("models.set_key", "Set API key...", self._set_key),
            ctx.button("models.delete_key", "Delete key", self._delete_key),
            ctx.button("models.list_models", "List models", self._list_models),
            ctx.button("models.test", "Test connection...", self._test),
            ctx.button("models.assign", "Use for an agent...", self._assign, primary=True),
        ):
            row.addWidget(button)
        self.body.addLayout(row)
        self.body.addWidget(
            muted(
                "Keys are kept in Windows Credential Manager, tied to the service's address. "
                "Claude Code uses your own Claude sign-in and needs no key here. "
                "Testing with a model sends one very small request, which may count toward "
                "limits or cost."
            )
        )

    def refresh(self) -> None:
        rows = [
            (
                CLAUDE_CODE,
                [
                    CLAUDE_CODE,
                    "Claude Code (your Claude plan)",
                    "runs the claude program",
                    "your sign-in",
                ],
            )
        ]
        rows += [
            (v.name, [v.name, v.type, v.base_url or "(set an address)", v.key.value])
            for v in self.app.providers.overview()
        ]
        fill(self.table, rows, first=True)

    def _provider(self, *, keyed: bool = False) -> str:
        name = selected_key(self.table)
        if name is None:
            raise NeedsFirstError("Select a provider first.")
        if keyed and name == CLAUDE_CODE:
            raise NeedsFirstError(
                "Claude Code signs in through its own program; it has no key here."
            )
        return name

    # What you can do

    def _set_key(self) -> None:
        name = self._provider(keyed=True)
        dialog = FormDialog(
            f"API key for {name}",
            [Text("key", "Key", secret=True)],
            [Action("save", "Save key", primary=True)],
            intro="The key is saved in Windows Credential Manager and sent only to this "
            "provider's address.",
        )
        if self.ctx.prompts.form(dialog) != "save":
            return
        server = self.app.providers.set_key(name, dialog.text("key").strip())
        self.ctx.prompts.info("Key saved", f"Saved for {server}.")
        self.refresh()

    def _delete_key(self) -> None:
        name = self._provider(keyed=True)
        if not self.ctx.prompts.confirm("Delete key", f"Delete the saved key for {name}?"):
            return
        found = self.app.providers.delete_key(name)
        self.ctx.say("Key deleted" if found else "There was no saved key")
        self.refresh()

    def _list_models(self) -> None:
        name = self._provider(keyed=True)
        self.ctx.run_async(
            f"List models of {name}",
            lambda: self.app.providers.models(name),
            lambda found: viewers.show_text(
                self.ctx, f"Models of {name}", "\n".join(found) or "No models reported."
            ),
        )

    def _test(self) -> None:
        name = self._provider()
        dialog = FormDialog(
            f"Test {name}",
            [
                Text("model", "Model", placeholder="uses the model in your routing settings"),
                Check("live", "Also send one very small request to the model"),
            ],
            [Action("test", "Test", primary=True)],
            intro="Without the request this only proves the service can be reached.",
        )
        if self.ctx.prompts.form(dialog) != "test":
            return
        live = bool(dialog.value("live"))
        model = dialog.text("model").strip() or None
        self.ctx.run_async(
            f"Test {name}",
            lambda: self.app.check_backend(name, live=live, model=model),
            lambda status: self._tested(name, status),
        )

    def _tested(self, name: str, status: HealthStatus) -> None:
        text = f"{_STATE[status.state]}.\n\n{status.detail}".strip()
        self.ctx.prompts.info(f"{name}: {_STATE[status.state]}", clean(text))

    def _assign(self) -> None:
        name = self._provider()
        agents = [view.definition.name for view in self.app.agents.overview()]
        dialog = FormDialog(
            f"Use {name} for an agent",
            [
                Choice("agent", "Agent", agents),
                Text("engine", "Engine", f"{name}:" if name != CLAUDE_CODE else CLAUDE_CODE),
            ],
            [Action("assign", "Make it the agent's first choice", primary=True)],
            intro="Write the engine as provider:model, for example ollama:qwen3.5:4b.",
        )
        if self.ctx.prompts.form(dialog) != "assign":
            return
        agent = dialog.text("agent")
        self.app.agents.assign(agent, dialog.text("engine"))
        self.ctx.say(f"{agent} now prefers {dialog.text('engine')}")

    def _add(self) -> None:
        dialog = FormDialog(
            "Add a provider",
            [
                Text("name", "Name", placeholder="lab"),
                Text("url", "Address", placeholder="http://localhost:8000/v1"),
            ],
            [Action("add", "Add", primary=True)],
            intro="For any service that speaks the OpenAI chat format.",
        )
        if self.ctx.prompts.form(dialog) != "add":
            return
        self.app.config.add_provider(dialog.text("name").strip(), dialog.text("url").strip())
        self.refresh()

    def _remove(self) -> None:
        name = self._provider(keyed=True)
        if self.ctx.prompts.confirm("Remove provider", f"Remove {name} from your settings?"):
            self.app.config.remove_provider(name)
            self.refresh()
