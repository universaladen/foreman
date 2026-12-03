"""Projects: add them, allow engines, load or draft plans, and see their objectives."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QListWidget, QListWidgetItem, QVBoxLayout

from foreman.desktop import viewers
from foreman.desktop.context import Context, NeedsFirstError
from foreman.desktop.forms import Action, Choice, FormDialog, Text
from foreman.desktop.pages.base import Page
from foreman.desktop.plan_text import plan_text
from foreman.desktop.widgets import card, fill, muted, section, select, selected_key, table
from foreman.domain.project import Project
from foreman.domain.task import TaskStatus
from foreman.service.app import PlanDraft
from foreman.service.dashboard import is_draft

_WARNING = (
    "A model wrote this plan. Read it, especially the commands: they will run on this "
    "computer, with your rights, when each task's work is checked."
)


class ProjectsPage(Page):
    key = "projects"
    title = "Projects"
    summary = "Your repositories, which engines may see them, and the work planned for them."

    def __init__(self, ctx: Context) -> None:
        super().__init__(ctx)
        self._filling = False
        for button in (
            ctx.button("projects.add", "Add project...", self._add, primary=True),
            ctx.button("projects.load_plan", "Load plan file...", self._load_plan),
            ctx.button("projects.draft_plan", "Draft a plan...", self._draft),
        ):
            self.toolbar.addWidget(button)

        columns = QHBoxLayout()
        columns.setSpacing(18)
        left, right = QVBoxLayout(), QVBoxLayout()
        left.addWidget(section("Projects"))
        self.projects = table(["Name", "Folder", "Objectives"], stretch=1)
        self.projects.itemSelectionChanged.connect(ctx.guard(self._project_picked))
        left.addWidget(self.projects, 1)
        right.addWidget(section("Engines allowed to see this project"))
        frame, inside = card()
        inside.addWidget(
            muted(
                "Nothing from a project is sent to an engine until you allow it here. "
                "This includes engines running on this computer."
            )
        )
        self.consent = QListWidget()
        self.consent.setMaximumHeight(170)
        ctx.controls.register("projects.consent", self.consent)
        self.consent.itemChanged.connect(
            lambda item: ctx.guard(lambda: self._consent_changed(item), "Allow engine")()
        )
        inside.addWidget(self.consent)
        right.addWidget(frame)
        right.addWidget(section("Objectives"))
        self.objectives = table(["Objective", "Done", "Accepted work lives on branch"], stretch=0)
        right.addWidget(self.objectives, 1)
        row = QHBoxLayout()
        row.addWidget(ctx.button("projects.report", "Report...", self._report))
        row.addWidget(ctx.button("projects.commands", "Allowed commands...", self._commands))
        row.addWidget(ctx.button("projects.sandbox", "Sandbox...", self._sandbox))
        right.addLayout(row)
        right.addWidget(
            muted(
                "Milestones and a view of a project's architecture are not built yet; "
                "tasks and their progress are on the Workflow page."
            )
        )
        columns.addLayout(left, 3)
        columns.addLayout(right, 2)
        self.body.addLayout(columns, 1)

    # What is shown

    def _current(self) -> Project | None:
        key = selected_key(self.projects)
        return next((p for p in self.app.projects() if p.id == key), None)

    def refresh(self) -> None:
        boards = [b for b in self.app.boards() if not is_draft(b.objective)]
        rows = []
        for project in self.app.projects():
            count = sum(1 for b in boards if b.project.id == project.id)
            rows.append((project.id, [project.name, project.root_path, str(count)]))
        fill(self.projects, rows)
        if selected_key(self.projects) is None and rows:
            self.projects.selectRow(0)
        self._project_picked()

    def _project_picked(self) -> None:
        project = self._current()
        self._filling = True
        self.consent.clear()
        if project is not None:
            for backend in self.app.backends():
                item = QListWidgetItem(backend)
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                allowed = backend in project.enabled_backends
                item.setCheckState(Qt.CheckState.Checked if allowed else Qt.CheckState.Unchecked)
                self.consent.addItem(item)
        self._filling = False
        rows = []
        for board in self.app.boards():
            if project is None or board.project.id != project.id or is_draft(board.objective):
                continue
            done = sum(t.status is TaskStatus.DONE for t in board.tasks)
            rows.append(
                (
                    board.objective.id,
                    [
                        board.objective.text,
                        f"{done} of {len(board.tasks)}",
                        board.integration_branch,
                    ],
                )
            )
        fill(self.objectives, rows)

    def _need_project(self) -> Project:
        project = self._current()
        if project is None:
            raise NeedsFirstError("Add or select a project first.")
        return project

    # What you can do

    def _add(self) -> None:
        folder = self.ctx.prompts.folder("Choose the project folder (a git repository)")
        if folder is None:
            return
        project = self.app.add_project(folder)
        self.ctx.say(f"Added {project.name}")
        self.refresh()
        select(self.projects, project.id)

    def _consent_changed(self, item: QListWidgetItem) -> None:
        if self._filling:
            return
        project = self._need_project()
        allowed = item.checkState() == Qt.CheckState.Checked
        try:
            self.app.set_backend_allowed(project.id, item.text(), allowed)
        finally:
            self.refresh()

    def _load_plan(self) -> None:
        project = self._need_project()
        path = self.ctx.prompts.open_file("Choose a plan file", "Plan files (*.toml)")
        if path is None:
            return
        plan = self.app.read_plan(path)
        dialog = FormDialog(
            "Load plan",
            actions=[Action("load", "Load and allow its commands", primary=True)],
            intro="These commands will run on this computer, with your rights, when each "
            "task's work is checked.",
            document=plan_text(plan),
        )
        if self.ctx.prompts.form(dialog) != "load":
            return
        self.app.create_objective(project.id, plan, approve_commands=True)
        self.ctx.say(f"Loaded {len(plan.task)} tasks")
        self.refresh()

    def _draft(self) -> None:
        project = self._need_project()
        dialog = FormDialog(
            "Draft a plan",
            [Text("goal", "Goal", multiline=True, placeholder="What should be done?")],
            [Action("start", "Draft the plan", primary=True)],
            intro="The project-manager agent reads the project (it cannot change anything) and "
            "proposes a plan. Hosted engines count against your plan or credit.",
        )
        if self.ctx.prompts.form(dialog) != "start":
            return
        goal = dialog.text("goal").strip()
        if not goal:
            raise NeedsFirstError("Say what you want done.")
        self.ctx.run_async(
            "Draft plan",
            lambda: self.app.draft_plan(project.name, goal),
            lambda draft: self._review_draft(project, draft),
        )

    def _review_draft(self, project: Project, draft: PlanDraft) -> None:
        dialog = FormDialog(
            "Review the drafted plan",
            actions=[
                Action("load", "Load and allow its commands", primary=True),
                Action("save", "Save to a file..."),
                Action("discard", "Discard"),
            ],
            intro=_WARNING,
            document=plan_text(draft.plan),
        )
        key = self.ctx.prompts.form(dialog)
        path = None
        if key == "save":
            path = self.ctx.prompts.save_file("Save plan", "plan.toml", "Plan files (*.toml)")
            key = "save" if path is not None else "discard"
        if key not in ("load", "save"):
            self.app.finish_draft(draft.task_id, keep=False)
            self.ctx.say("Plan discarded")
            return
        self.app.finish_draft(draft.task_id, keep=True)
        if path is not None:
            path.write_text(draft.text, encoding="utf-8")
            self.ctx.say(f"Plan saved to {path}")
        else:
            self.app.create_objective(project.id, draft.plan, approve_commands=True)
            self.ctx.say(f"Loaded {len(draft.plan.task)} tasks")
        self.refresh()

    def _commands(self) -> None:
        project = self._need_project()
        granted = self.app.granted_commands(project.name)
        if not granted:
            self.ctx.prompts.info("Allowed commands", "No command is allowed for this project yet.")
            return
        choices = {f"{item.summary} [{item.id[:13]}]": item.id for item in granted}
        dialog = FormDialog(
            "Allowed commands",
            [Choice("command", "Command", list(choices))],
            [Action("revoke", "Withdraw approval")],
            intro="This project may run these without asking.",
        )
        if self.ctx.prompts.form(dialog) != "revoke":
            return
        self.app.revoke_approval(choices[dialog.text("command")])
        self.ctx.say("Approval withdrawn")

    def _sandbox(self) -> None:
        project = self._need_project()
        dialog = FormDialog(
            "Sandbox",
            [
                Text(
                    "image",
                    "Docker image (empty = this computer)",
                    project.sandbox_image or "",
                    placeholder="python:3.12-slim",
                )
            ],
            [Action("save", "Save", primary=True)],
            intro="In a sandbox, checks run in a Linux container with no network and a "
            "read-only copy of the work. Pull the image yourself first. Changing or removing "
            "a sandbox withdraws the commands you allowed.",
        )
        if self.ctx.prompts.form(dialog) != "save":
            return
        image = dialog.text("image").strip() or None
        self.app.set_sandbox(project.name, image)
        self.ctx.say(f"Checks run in {image}" if image else "Checks run on this computer")
        self.refresh()

    def _report(self) -> None:
        objective = selected_key(self.objectives)
        if objective is None:
            raise NeedsFirstError("Select an objective first.")
        viewers.show_report(self.ctx, objective)
