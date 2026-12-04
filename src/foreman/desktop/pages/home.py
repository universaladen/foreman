"""Home: say what you want changed, follow it, and decide whether to take it."""

from collections.abc import Sequence
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QTextCharFormat
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QLineEdit, QPushButton, QTextEdit

from foreman.desktop import adding, decisions, runs
from foreman.desktop.context import Context, NeedsFirstError
from foreman.desktop.format import BAD, COLORS, GOOD, duration
from foreman.desktop.forms import Action, FormDialog
from foreman.desktop.pages.base import Page
from foreman.desktop.plan_text import PLAN_WARNING, plan_text
from foreman.desktop.progress import Progress, Stage, progress
from foreman.desktop.widgets import card, muted
from foreman.domain.backend import HealthState
from foreman.domain.project import Project
from foreman.domain.task import CommandCheck, Task, TaskStatus
from foreman.security.display import clean
from foreman.service.app import ObjectiveBoard, PlanDraft, RunReport, TaskDetail
from foreman.service.dashboard import is_draft
from foreman.service.delivery import Changes, DeliveryState

DRAFT_LABEL = "Draft plan"
_STEPS = ("Plan approved", "Work tested", "Your review", "In your project")
_OVER = (TaskStatus.DONE, TaskStatus.CANCELLED)
_LOCAL = "ollama"
_NEXT = "Type your next change above."

Lines = Sequence[tuple[str, str]]
"""Text to show, one line each, with a tone name or empty for ordinary text."""


def _plural(count: int, word: str) -> str:
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def _files(changes: Changes) -> str:
    if not changes.files:
        return "No files were changed."
    names = ", ".join(changes.files[:4])
    if len(changes.files) > 4:
        names += f" and {len(changes.files) - 4} more"
    return f"{_plural(len(changes.files), 'file')} changed: {names}."


def _diff_lines(changes: Changes) -> list[tuple[str, str]]:
    """The difference without git's bookkeeping."""
    lines: list[tuple[str, str]] = []
    in_hunk = False
    for line in clean(changes.diff).rstrip("\n").split("\n"):
        if line.startswith("diff --git "):
            in_hunk = False
            lines.append(("", line.rpartition(" b/")[2]))
        elif line.startswith("@@"):
            in_hunk = True
        elif in_hunk:
            tone = GOOD if line.startswith("+") else BAD if line.startswith("-") else ""
            lines.append((tone, line))
        elif line.startswith(("new file", "deleted file", "Binary files")):
            lines.append(("", line))
    if changes.cut:
        lines.append(("", "... too long to show here in full."))
    return lines


def _test_headline(detail: TaskDetail) -> str:
    evidence = detail.evidence
    passed = []
    for check in detail.task.acceptance_checks:
        if isinstance(check, CommandCheck) and evidence:
            result = evidence.check_result(check.id)
            if result and result.passed:
                passed.append(check.description)
    if len(passed) == 1:
        return f"The test passed: {passed[0]}"
    if passed:
        return f"All {len(passed)} tests passed"
    return f"Ready for your review: {detail.task.title}"


class HomePage(Page):
    key = "home"
    title = "Home"
    headline = "What do you want changed?"

    def __init__(self, ctx: Context) -> None:
        super().__init__(ctx)
        self._filling = False
        self._pinned: str | None = None
        """An objective opened from History, shown instead of the newest."""
        self._board: ObjectiveBoard | None = None
        self._task: Task | None = None
        self._drafting_for = ""
        self._shown: tuple[tuple[str, str], ...] = ()

        self.project = QComboBox()
        self.project.setMinimumWidth(220)
        ctx.controls.register("home.project", self.project)
        self.project.currentIndexChanged.connect(ctx.guard(self._project_picked))
        self.toolbar.addWidget(self.project)
        self.toolbar.addWidget(ctx.button("home.add", "Add folder...", self._add_folder))

        ask = QHBoxLayout()
        ask.setSpacing(8)
        self.goal = QLineEdit()
        self.goal.setPlaceholderText("For example: add a discount function to shop.py")
        self.goal.setMinimumHeight(36)
        ctx.controls.register("home.goal", self.goal)
        self.goal.returnPressed.connect(ctx.guard(self._make_plan, "Make a plan"))
        ask.addWidget(self.goal, 1)
        self.plan_button = ctx.button("home.plan", "Make a plan", self._make_plan, primary=True)
        self.plan_button.setMinimumHeight(36)
        ask.addWidget(self.plan_button)
        self.body.addLayout(ask)

        self.steps = QLabel()
        self.steps.setTextFormat(Qt.TextFormat.RichText)
        self.body.addWidget(self.steps)

        frame, inside = card()
        inside.setSpacing(10)
        self.asked = muted()
        self.status = QLabel()
        self.status.setProperty("role", "headline")
        self.status.setWordWrap(True)
        self.note = muted()
        for label in (self.asked, self.status, self.note):
            label.setTextFormat(Qt.TextFormat.PlainText)
            inside.addWidget(label)
        self.view = QTextEdit()
        self.view.setReadOnly(True)
        self.view.setObjectName("home.changes")
        self.view.setStyleSheet("font-family: Consolas, 'Courier New', monospace;")
        inside.addWidget(self.view, 5)
        inside.addStretch(1)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.buttons: dict[str, QPushButton] = {
            "details": ctx.button("home.details", "Details", self._details),
            "stop": ctx.button("home.stop", "Stop", self._stop),
            "reject": ctx.button("home.reject", "Send back with a note", self._reject),
            "approve": ctx.button(
                "home.approve", "Approve and continue", self._approve, primary=True
            ),
            "start": ctx.button("home.start", "Start the work", self._start, primary=True),
            "allow": ctx.button("home.allow", "Allow commands...", self._allow, primary=True),
            "retry": ctx.button("home.retry", "Try again", self._retry, primary=True),
            "add_work": ctx.button("home.add_work", "Add to my project", self._add, primary=True),
        }
        for name, button in self.buttons.items():
            row.addWidget(button)
            if name == "details":
                row.addStretch(1)
        inside.addLayout(row)
        self.body.addWidget(frame, 1)

    @property
    def live(self) -> bool:
        """The time spent is on screen, so it is redrawn while work runs."""
        return self._task is not None and self._task.status in (
            TaskStatus.RUNNING,
            TaskStatus.VERIFYING,
        )

    # What is shown

    def _current_project(self) -> Project | None:
        key = self.project.currentData()
        return next((p for p in self.app.projects() if p.id == key), None)

    def refresh(self) -> None:
        projects = self.app.projects()
        keep = self.project.currentData()
        self._filling = True
        self.project.clear()
        for item in projects:
            self.project.addItem(item.name, item.id)
        index = self.project.findData(keep)
        self.project.setCurrentIndex(index if index >= 0 else len(projects) - 1)
        self.project.setVisible(bool(projects))
        self._filling = False
        self._show()

    def open(self, target: str | None) -> None:
        if target is None:
            return
        board = self.app.boards(target)[0]
        self._pinned = board.objective.id
        self._filling = True
        self.project.setCurrentIndex(self.project.findData(board.project.id))
        self._filling = False
        self._show()

    def _project_picked(self) -> None:
        if not self._filling:
            self._pinned = None
            self._show()

    def _find_board(self, project: Project) -> ObjectiveBoard | None:
        boards = [
            b for b in self.app.boards() if b.project.id == project.id and not is_draft(b.objective)
        ]
        pinned = next((b for b in boards if b.objective.id == self._pinned), None)
        return pinned or (boards[-1] if boards else None)

    def _show(self) -> None:
        project = self._current_project()
        drafting = self.ctx.engine.busy(DRAFT_LABEL)
        self.goal.setEnabled(project is not None)
        self.plan_button.setEnabled(project is not None and not drafting)
        self._board = self._find_board(project) if project and not drafting else None
        self._task = None
        if drafting:
            self._present(
                Stage.NONE,
                "Writing a plan...",
                f"The model is reading {self._drafting_for or 'your project'}. On this computer "
                "that can take a few minutes. You will be asked to approve the plan.",
                buttons=("stop",),
            )
        elif project is None:
            self._present(
                Stage.NONE,
                "Add a project to begin",
                "Press Add folder and pick a folder that is a git repository with at least one "
                "commit. Nothing in it changes until you approve.",
            )
        elif self._board is None:
            self._present(
                Stage.NONE,
                "Nothing here yet",
                "Type the change you want above, then press Make a plan.",
            )
        else:
            self._show_board(self._board)

    def _show_board(self, board: ObjectiveBoard) -> None:
        found = progress(self.app, board)
        task = self._task = found.focus
        if task is None:
            self._show_finished(found)
            return
        match task.status:
            case TaskStatus.AWAITING_APPROVAL:
                self._present(
                    found.stage,
                    "Foreman needs your permission",
                    f"To check '{task.title}' it wants to run:",
                    [("", item.summary) for item in self.app.requests_for(task.id)],
                    ("details", "allow"),
                )
            case TaskStatus.REVIEWING:
                self._show_review(board, task, found.stage)
            case TaskStatus.RUNNING | TaskStatus.VERIFYING:
                self._show_working(task, found.stage)
            case TaskStatus.BLOCKED | TaskStatus.FAILED:
                blocked = task.status is TaskStatus.BLOCKED
                self._present(
                    found.stage,
                    f"Stopped: {task.title}",
                    task.status_detail or "The task could not be finished.",
                    buttons=("details", "retry") if blocked else ("details",),
                )
            case _:
                self._show_waiting(task, found.stage)

    def _show_waiting(self, task: Task, stage: Stage) -> None:
        if self.ctx.engine.busy(runs.RUN_LABEL):
            self._present(stage, "Starting...", task.title, buttons=("details", "stop"))
        elif task.status is TaskStatus.PENDING:
            self._present(
                stage,
                f"Waiting: {task.title}",
                "It depends on work that is not finished. See Details.",
                buttons=("details",),
            )
        else:
            again = task.status is TaskStatus.REWORK
            self._present(
                stage,
                "Ready to try again" if again else "Ready to start",
                (task.status_detail if again else "") or task.title,
                buttons=("details", "start"),
            )

    def _show_working(self, task: Task, stage: Stage) -> None:
        running = next(iter(self.app.dashboard.running(task.id)), None)
        parts = []
        if running and running.engine:
            parts.append(f"{running.engine} has been at it for {duration(running.elapsed)}.")
        here = self.ctx.engine.busy(runs.RUN_LABEL)
        if here or self.ctx.engine.busy("Run checks"):
            parts.append("You will be asked to review the result.")
        else:
            parts.append("It was started outside this window.")
        verb = "Testing" if task.status is TaskStatus.VERIFYING else "Working on"
        self._present(
            stage,
            f"{verb}: {task.title}",
            " ".join(parts),
            buttons=("details", "stop") if here else ("details",),
        )

    def _is_last(self, board: ObjectiveBoard, task: Task) -> bool:
        """Whether approving this task finishes work that has files to add."""
        others = all(t.status in _OVER for t in board.tasks if t.id != task.id)
        return others and any(t.writes_files for t in board.tasks)

    def _adds(self, board: ObjectiveBoard, task: Task) -> bool:
        return self._is_last(board, task) and bool(self.app.delivery.preview(task.id).files)

    def _show_review(self, board: ObjectiveBoard, task: Task, stage: Stage) -> None:
        detail = self.app.task_detail(task.id)
        needed = [b for b in detail.blockers if not b.startswith("awaiting review")]
        last = self._is_last(board, task)
        # The last approval adds everything, so everything is what is shown.
        delivery = self.app.delivery
        changes = delivery.preview(task.id) if last else delivery.task_changes(task.id)
        notes = [_files(changes)]
        if changes.files:
            notes.append("Your own copy is untouched until you approve.")
        diff = detail.evidence.diff if detail.evidence else None
        if diff and diff.flagged_paths:
            notes.append("Check carefully, flagged: " + ", ".join(diff.flagged_paths) + ".")
        if needed:
            notes.append("Still needed: " + "; ".join(needed) + ". Open Details.")
        lines = _diff_lines(changes) if changes.files else []
        if not changes.files and detail.runs:
            lines = [("", line) for line in clean(detail.runs[-1].summary).strip().split("\n")]
        self.buttons["approve"].setText(
            "Approve and add to my project" if last and changes.files else "Approve and continue"
        )
        self._present(
            stage,
            "This needs your judgement" if needed else _test_headline(detail),
            " ".join(notes),
            lines,
            ("details", "reject") if needed else ("details", "reject", "approve"),
        )

    def _show_finished(self, found: Progress) -> None:
        delivery = found.delivery
        if found.problem:
            self._present(found.stage, "Something is wrong with this work", found.problem)
        elif delivery is None:
            self._present(
                Stage.NONE,
                "This work was cancelled",
                "Type the change you want above, then press Make a plan.",
            )
        elif delivery.state is DeliveryState.WAITING:
            where = f"your branch {delivery.branch}" if delivery.branch else "your project"
            self._present(
                found.stage,
                "Approved, but not in your project yet",
                f"{_files(delivery.changes)} Adding puts it on {where}.",
                _diff_lines(delivery.changes),
                ("add_work",),
            )
        elif delivery.state is DeliveryState.ADDED:
            self._present(found.stage, "Done. The change is in your project", _NEXT)
        else:
            self._present(found.stage, "Finished. No files needed changing", _NEXT)

    def _present(
        self,
        stage: Stage,
        status: str,
        note: str,
        lines: Lines = (),
        buttons: tuple[str, ...] = (),
    ) -> None:
        steps = []
        for number, name in enumerate(_STEPS):
            if number < stage:
                steps.append(f"<span style='color:{COLORS[GOOD]}'>&#10003; {name}</span>")
            elif number == stage and self._board is not None:
                steps.append(f"<b>{number + 1}. {name}</b>")
            else:
                steps.append(f"{number + 1}. {name}")
        self.steps.setText("&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;".join(steps))
        asked = self._board.objective.text if self._board else ""
        self.asked.setText(clean(asked))
        self.asked.setVisible(bool(asked))
        self.status.setText(clean(status))
        self.note.setText(clean(note))
        self.view.setVisible(bool(lines))
        self._write(tuple(lines))
        for name, button in self.buttons.items():
            button.setVisible(name in buttons)

    def _write(self, lines: tuple[tuple[str, str], ...]) -> None:
        """Rewrite the text only when it differs, so reading is not interrupted."""
        if lines == self._shown:
            return
        self._shown = lines
        self.view.clear()
        cursor = self.view.textCursor()
        for tone, text in lines:
            style = QTextCharFormat()
            if tone:
                style.setForeground(QColor(COLORS[tone]))
            cursor.insertText(clean(text) + "\n", style)
        self.view.moveCursor(cursor.MoveOperation.Start)

    # What you can do

    def _add_folder(self) -> None:
        folder: Path | None = self.ctx.prompts.folder(
            "Choose the project folder (a git repository)"
        )
        if folder is None:
            return
        project = self.app.add_project(folder)
        self.ctx.say(f"Added {project.name}")
        self.refresh()
        self.project.setCurrentIndex(self.project.findData(project.id))

    def _need_project(self) -> Project:
        project = self._current_project()
        if project is None:
            raise NeedsFirstError("Add a project folder first.")
        return project

    def _allowed_to_read(self, project: Project) -> str | None:
        """The engine that will write the plan, once the project allows it."""
        routing = self.app.settings.routing
        order = routing.agents.get("project-manager", routing.default)
        backends = [preference.partition(":")[0] for preference in order]
        allowed = next((b for b in backends if b in project.enabled_backends), None)
        if allowed is not None:
            return allowed
        backend = backends[0]
        where = (
            "It runs on this computer."
            if backend == _LOCAL
            else "It is a hosted service, so the files are sent to it."
        )
        if not self.ctx.prompts.confirm(
            f"Allow {backend} to read {project.name}?",
            f"To do this work, {backend} has to read the project's files. {where} "
            "You can withdraw this under Advanced, on the Projects screen.",
        ):
            return None
        self.app.set_backend_allowed(project.id, backend, True)
        return backend

    def _make_plan(self) -> None:
        project = self._need_project()
        goal = self.goal.text().strip()
        if not goal:
            raise NeedsFirstError("Type the change you want first.")
        if self.ctx.engine.busy(DRAFT_LABEL):
            raise NeedsFirstError("A plan is already being written.")
        backend = self._allowed_to_read(project)
        if backend is None:
            return

        async def draft() -> PlanDraft:
            if backend == _LOCAL:
                health = await self.app.check_backend(backend)
                if health.state is HealthState.UNREACHABLE:
                    raise NeedsFirstError(
                        "Ollama isn't running. Start it from the Start menu, then try again."
                    )
                if health.state is not HealthState.HEALTHY:
                    raise NeedsFirstError(f"Ollama is not ready: {health.detail}")
            return await self.app.draft_plan(project.id, goal)

        self._drafting_for = project.name
        self._pinned = None
        self.ctx.run_async(DRAFT_LABEL, draft, lambda found: self._review_plan(project, found))
        self._show()

    def _review_plan(self, project: Project, draft: PlanDraft) -> None:
        dialog = FormDialog(
            "Review the plan",
            actions=[
                Action("start", "Approve plan and start", primary=True),
                Action("discard", "Discard"),
            ],
            intro=PLAN_WARNING + " Approving allows those commands for this project.",
            document=plan_text(draft.plan),
        )
        if self.ctx.prompts.form(dialog) != "start":
            self.app.finish_draft(draft.task_id, keep=False)
            self.ctx.say("Plan discarded")
            self.refresh()
            return
        self.app.finish_draft(draft.task_id, keep=True)
        board = self.app.create_objective(project.id, draft.plan, approve_commands=True)
        self.goal.clear()
        self._pinned = board.objective.id
        self._run(board.objective.id)

    def _run(self, objective_id: str) -> None:
        if self.ctx.engine.busy(runs.RUN_LABEL):
            self.ctx.prompts.info(runs.RUN_LABEL, "Other work is running. Start this when it ends.")
        else:
            self.ctx.run_async(
                runs.RUN_LABEL,
                lambda: self.app.run(objective_reference=objective_id),
                self._ran,
            )
        self.refresh()

    def _ran(self, report: RunReport) -> None:
        self.refresh()
        if report.paused or report.refused or report.waiting or report.needs_consent:
            self.ctx.prompts.info("Not all of the work could run", runs.summarize(report))

    def _need_board(self) -> ObjectiveBoard:
        if self._board is None:
            raise NeedsFirstError("There is no work to act on.")
        return self._board

    def _need_task(self) -> Task:
        if self._task is None:
            raise NeedsFirstError("There is no task to act on.")
        return self._task

    def _start(self) -> None:
        self._run(self._need_board().objective.id)

    def _stop(self) -> None:
        stopped = runs.stop_run(self.ctx)
        for job in list(self.ctx.engine.jobs.values()):
            if job.label == DRAFT_LABEL:
                job.cancel()
                stopped = True
        if stopped:
            self.ctx.say("Stopping...")

    def _details(self) -> None:
        self.ctx.navigate("workflow", self._need_task().id)

    def _reject(self) -> None:
        board, task = self._need_board(), self._need_task()
        if decisions.send_back(self.ctx, task.id):
            self._run(board.objective.id)

    def _approve(self) -> None:
        board, task = self._need_board(), self._need_task()
        adds = self._adds(board, task)
        # The button says what it does; only flagged changes need a second question.
        if decisions.approve(self.ctx, task.id, always_ask=False) is None:
            return
        self._pinned = board.objective.id
        try:
            if self.app.task_detail(task.id).task.status is not TaskStatus.DONE:
                return
            if adds:
                adding.add(self.ctx, board.objective.id)
            elif any(t.id != task.id and t.status not in _OVER for t in board.tasks):
                self._run(board.objective.id)
        finally:
            self.refresh()

    def _allow(self) -> None:
        board, task = self._need_board(), self._need_task()
        decisions.allow(self.ctx, task.id, lambda: self._run(board.objective.id))

    def _retry(self) -> None:
        board, task = self._need_board(), self._need_task()
        self.app.retry_task(task.id)
        self._run(board.objective.id)

    def _add(self) -> None:
        board = self._need_board()
        try:
            adding.add(self.ctx, board.objective.id)
        finally:
            self.refresh()
