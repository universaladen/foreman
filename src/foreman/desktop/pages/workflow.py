"""Workflow: the task board, dependencies, history and approvals."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QTextEdit,
    QVBoxLayout,
)

from foreman.core.rollback import RollbackPlan
from foreman.desktop import runs, viewers
from foreman.desktop.context import Context, NeedsFirstError
from foreman.desktop.format import BOARD, day_and_clock, duration, status_label, tokens
from foreman.desktop.forms import Action, Check, Choice, FormDialog, Text
from foreman.desktop.pages.base import Page
from foreman.domain.safety import ActionKind, Approval
from foreman.domain.task import CommandCheck, ManualCheck, SummaryCheck, Task, TaskStatus
from foreman.security.display import clean
from foreman.service.app import ObjectiveBoard, TaskDetail
from foreman.service.dashboard import is_draft

_TERMINAL = (TaskStatus.DONE, TaskStatus.FAILED, TaskStatus.CANCELLED)
_OUTPUT_LINES = 20


def _check_lines(detail: TaskDetail) -> list[str]:
    lines = []
    evidence = detail.evidence
    for check in detail.task.acceptance_checks:
        if isinstance(check, ManualCheck):
            verdict = evidence.sign_off(check.id) if evidence else None
            state = (
                "awaiting you"
                if verdict is None
                else "approved"
                if verdict.approved
                else "REJECTED"
            )
            lines.append(f"- **{state}**: {check.description} (you judge this)")
            continue
        result = evidence.check_result(check.id) if evidence else None
        state = "not run" if result is None else "passed" if result.passed else "FAILED"
        how = (
            f"`{' '.join(check.argv)}`"
            if isinstance(check, CommandCheck)
            else "the reply must mention " + ", ".join(check.mentions)
            if isinstance(check, SummaryCheck) and check.mentions
            else "the reply must contain a valid plan"
        )
        lines.append(f"- **{state}**: {check.description} ({how})")
        if result and not result.passed and result.output_excerpt.strip():
            tail = result.output_excerpt.rstrip().splitlines()[-_OUTPUT_LINES:]
            lines += ["", "  ```", *(f"  {line}" for line in tail), "  ```", ""]
    return lines


def request_lines(requests: list[Approval]) -> list[str]:
    lines = []
    for item in requests:
        warning = " **(installs packages)**" if item.action is ActionKind.DEPENDENCY_INSTALL else ""
        lines.append(f"- {item.summary}{warning}")
    return lines


def rollback_text(plan: RollbackPlan) -> str:
    lines = [
        f"Move Foreman's integration branch back to {plan.to_commit[:12]}.",
        f"Reopen {len(plan.reopen)} task(s):",
        *(f"  {task.title}" for task in plan.reopen),
        "Forget the memory notes those tasks left.",
    ]
    if plan.your_branches:
        lines += [
            "",
            "Your own branches already contain this work and are NOT changed.",
            "To undo it there:",
        ]
        lines += [f"  {command}" for command in plan.revert_commands()]
    return clean(chr(10).join(lines))


def detail_markdown(
    detail: TaskDetail, titles: dict[str, str], requests: list[Approval] | None = None
) -> str:
    task = detail.task
    lines = [
        f"## {task.title}",
        f"**{status_label(task.status)}** | {task.agent} agent | "
        f"attempt {task.attempts} of {task.max_attempts}",
    ]
    if task.status_detail:
        lines.append(f"\n*{task.status_detail}*")
    if requests:
        lines += ["", "### Waiting for you to allow", *request_lines(requests)]
    lines += ["", task.description, ""]
    lines.append("**May change:** " + (", ".join(task.file_scope) or "nothing (read-only)"))
    if task.depends_on:
        lines.append("\n**After:** " + ", ".join(titles.get(d, d) for d in task.depends_on))
    lines += ["", "### Checks", *_check_lines(detail)]
    diff = detail.evidence.diff if detail.evidence else None
    if diff:
        lines += ["", f"### Files changed ({len(diff.changed_paths)})"]
        for path in diff.changed_paths:
            flag = ""
            if path in diff.out_of_scope_paths:
                flag = " **(outside scope)**"
            if path in diff.secret_paths:
                flag += " **(possible password or key)**"
            if path in diff.weakened_test_paths:
                flag += " **(test deleted)**"
            lines.append(f"- `{path}`{flag}")
    if detail.evidence and detail.evidence.reviews:
        last = detail.evidence.reviews[-1]
        verdict = "approved" if last.approved else "rejected: " + "; ".join(last.findings)
        lines += ["", f"**Review:** {verdict}"]
    if detail.runs and detail.runs[-1].summary.strip():
        quoted = detail.runs[-1].summary.strip().splitlines()
        lines += ["", f"### What the {detail.runs[-1].agent} agent reported", ""]
        lines += [f"> {line}" for line in quoted[:40]]
    if detail.runs:
        lines += ["", "### Attempts"]
        for run in detail.runs:
            engine = f"{run.backend_id}:{run.model}" if run.model else run.backend_id
            spent = ""
            if run.finished_at:
                spent = f", {duration(run.finished_at - run.started_at)}"
            used = f", {tokens(run.usage.input_tokens)} in / {tokens(run.usage.output_tokens)} out"
            failure = f" - {run.failure.category}: {run.failure.message}" if run.failure else ""
            lines.append(
                f"{run.attempt}. {engine}, {run.status}{spent}{used}, "
                f"started {day_and_clock(run.started_at)}{failure}"
            )
    needed = [b for b in detail.blockers if not b.startswith("awaiting review")]
    if needed:
        lines += ["", "### Still needed", *(f"- {blocker}" for blocker in needed)]
    return clean("\n".join(lines))


class WorkflowPage(Page):
    key = "workflow"
    title = "Workflow"
    summary = "The task board. Select a task to see its history and decide what happens next."

    def __init__(self, ctx: Context) -> None:
        super().__init__(ctx)
        self.selected: str | None = None
        self._boards: dict[str, ObjectiveBoard] = {}
        self._filling = False

        self.objective = QComboBox()
        self.objective.setMinimumWidth(340)
        ctx.controls.register("workflow.objective", self.objective)
        self.objective.currentIndexChanged.connect(ctx.guard(self._fill_board))
        self.toolbar.addWidget(self.objective)
        self.toolbar.addWidget(
            ctx.button(
                "workflow.report",
                "Report...",
                lambda: viewers.show_report(ctx, self._objective_id()),
            )
        )
        self.toolbar.addWidget(
            ctx.button(
                "workflow.run_all", "Run ready tasks", lambda: runs.run_tasks(ctx), primary=True
            )
        )

        columns = QHBoxLayout()
        columns.setSpacing(10)
        self.lists: dict[str, QListWidget] = {}
        for name, _statuses in BOARD:
            holder = QVBoxLayout()
            header = QLabel(name)
            header.setProperty("role", "section")
            holder.addWidget(header)
            column = QListWidget()
            column.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
            column.setWordWrap(True)
            column.setMinimumWidth(120)
            column.currentItemChanged.connect(lambda item, _prev, who=name: self._picked(who, item))
            self.lists[name] = column
            holder.addWidget(column, 1)
            columns.addLayout(holder, 1)
        self.body.addLayout(columns, 3)

        self.detail = QTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setObjectName("workflow.detail")
        self.body.addWidget(self.detail, 4)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.buttons = {
            "run_task": ctx.button("workflow.run_task", "Run this task", self._run_task),
            "approve": ctx.button("workflow.approve", "Approve...", self._approve, primary=True),
            "reject": ctx.button("workflow.reject", "Reject...", self._reject),
            "signoff": ctx.button("workflow.signoff", "Sign off a check...", self._sign_off),
            "retry": ctx.button("workflow.retry", "Retry", self._retry),
            "allow": ctx.button("workflow.allow", "Allow commands...", self._allow, primary=True),
            "refuse": ctx.button("workflow.refuse", "Refuse...", self._refuse),
            "rollback": ctx.button("workflow.rollback", "Roll back...", self._roll_back),
            "cancel": ctx.button("workflow.cancel", "Cancel task", self._cancel),
        }
        row.addStretch(1)
        for button in self.buttons.values():
            row.addWidget(button)
        self.body.addLayout(row)
        self._set_buttons(None)

    # What is shown

    def _objective_id(self) -> str | None:
        data = self.objective.currentData()
        return None if data is None else str(data)

    def refresh(self) -> None:
        boards: dict[str, ObjectiveBoard] = {
            b.objective.id: b for b in self.app.boards() if not is_draft(b.objective)
        }
        keep = self._objective_id()
        self._filling = True
        self._boards = boards
        self.objective.clear()
        for key, board in boards.items():
            done = sum(t.status is TaskStatus.DONE for t in board.tasks)
            label = f"{board.project.name}: {board.objective.text[:60]} ({done}/{len(board.tasks)})"
            self.objective.addItem(label, key)
        index = self.objective.findData(keep)
        self.objective.setCurrentIndex(index if index >= 0 else max(len(boards) - 1, 0))
        self._filling = False
        self._fill_board()

    def _fill_board(self) -> None:
        if self._filling:
            return
        board = self._boards.get(self._objective_id() or "")
        self._filling = True
        for name, statuses in BOARD:
            column = self.lists[name]
            column.clear()
            tasks = [t for t in (board.tasks if board else ()) if t.status in statuses]
            for task in tasks:
                item = QListWidgetItem(f"{task.title}\n{task.agent}")
                item.setData(Qt.ItemDataRole.UserRole, task.id)
                item.setToolTip(status_label(task.status))
                column.addItem(item)
        self._filling = False
        if not self._select(self.selected):
            self.selected = None
            self.detail.setPlainText(
                "Select a task to see its details."
                if board
                else "There are no objectives yet. Load or draft a plan on the Projects page."
            )
            self._set_buttons(None)

    def _select(self, task_id: str | None) -> bool:
        if task_id is None:
            return False
        for column in self.lists.values():
            for row in range(column.count()):
                item = column.item(row)
                if item is not None and item.data(Qt.ItemDataRole.UserRole) == task_id:
                    column.setCurrentItem(item)
                    return True
        return False

    def _picked(self, column_name: str, item: QListWidgetItem | None) -> None:
        if self._filling or item is None:
            return
        self._filling = True
        for name, column in self.lists.items():
            if name != column_name:
                column.clearSelection()
                column.setCurrentRow(-1)
        self._filling = False
        self.selected = str(item.data(Qt.ItemDataRole.UserRole))
        self._show_detail()

    def _show_detail(self) -> None:
        if self.selected is None:
            return
        detail = self.app.task_detail(self.selected)
        titles: dict[str, str] = {t.id: t.title for b in self._boards.values() for t in b.tasks}
        requests = self.app.requests_for(self.selected)
        self.detail.setMarkdown(detail_markdown(detail, titles, requests))
        self._set_buttons(detail.task)

    def _set_buttons(self, task: Task | None) -> None:
        status = task.status if task else None
        manual = task is not None and any(
            isinstance(c, ManualCheck) for c in task.acceptance_checks
        )
        enabled = {
            "run_task": status in (TaskStatus.READY, TaskStatus.REWORK),
            "approve": status is TaskStatus.REVIEWING,
            "reject": status is TaskStatus.REVIEWING,
            "signoff": status is TaskStatus.REVIEWING and manual,
            "retry": status is TaskStatus.BLOCKED,
            "allow": status is TaskStatus.AWAITING_APPROVAL,
            "refuse": status is TaskStatus.AWAITING_APPROVAL,
            "rollback": status is TaskStatus.DONE and task is not None and task.writes_files,
            "cancel": status is not None and status not in _TERMINAL,
        }
        for name, button in self.buttons.items():
            button.setEnabled(bool(enabled[name]))

    def open(self, target: str | None) -> None:
        if target is None:
            return
        task = self.app.task_detail(target).task
        self.selected = task.id
        index = self.objective.findData(task.objective_id)
        if index >= 0:
            self.objective.setCurrentIndex(index)
        self.refresh()

    # What you can do

    def _need_task(self) -> str:
        if self.selected is None:
            raise NeedsFirstError("Select a task first.")
        return self.selected

    def _after(self) -> None:
        self.refresh()
        self._show_detail()

    def _run_task(self) -> None:
        runs.run_tasks(self.ctx, self._need_task())

    def _approve(self) -> None:
        task_id = self._need_task()
        detail = self.app.task_detail(task_id)
        diff = detail.evidence.diff if detail.evidence else None
        flagged = bool(diff and diff.flagged_paths)
        flagged = flagged or bool(detail.task.writes_files and diff and not diff.changed_paths)
        notes = [f"Approve '{detail.task.title}'? The work joins the objective's branch."]
        if detail.blockers:
            notes.append("Still needed first: " + "; ".join(detail.blockers))
        if diff and diff.flagged_paths:
            notes.append("FLAGGED: " + ", ".join(diff.flagged_paths))
        fields = [Check("accept_flagged", "I have read the flagged items and accept them")]
        dialog = FormDialog(
            "Approve work",
            fields if flagged else (),
            [Action("approve", "Approve", primary=True)],
            intro="\n\n".join(notes),
        )
        if self.ctx.prompts.form(dialog) != "approve":
            return
        accept = bool(dialog.value("accept_flagged")) if flagged else False
        result = self.app.review_task(task_id, approved=True, accept_flagged=accept)
        if result.blockers:
            self.ctx.prompts.info("Not finished yet", "Still needed: " + "; ".join(result.blockers))
        self._after()

    def _reject(self) -> None:
        task_id = self._need_task()
        dialog = FormDialog(
            "Reject work",
            [Text("findings", "What is wrong", multiline=True)],
            [Action("reject", "Reject", primary=True)],
            intro="The agent is told this and tries again.",
        )
        if self.ctx.prompts.form(dialog) != "reject":
            return
        self.app.review_task(task_id, approved=False, findings=(dialog.text("findings"),))
        self._after()

    def _sign_off(self) -> None:
        task_id = self._need_task()
        task = self.app.task_detail(task_id).task
        checks = {c.description: c.id for c in task.acceptance_checks if isinstance(c, ManualCheck)}
        dialog = FormDialog(
            "Sign off a check",
            [
                Choice("check", "Check", list(checks)),
                Choice("verdict", "Your verdict", ["Approve", "Reject"]),
                Text("note", "Note (optional)", multiline=True),
            ],
            [Action("save", "Save verdict", primary=True)],
            intro="Some checks only you can judge.",
        )
        if self.ctx.prompts.form(dialog) != "save":
            return
        self.app.sign_off(
            task_id,
            checks[dialog.text("check")],
            approved=dialog.text("verdict") == "Approve",
            note=dialog.text("note"),
        )
        self._after()

    def _allow(self) -> None:
        task_id = self._need_task()
        requests = self.app.requests_for(task_id)
        dialog = FormDialog(
            "Allow commands",
            actions=[Action("allow", "Allow these commands", primary=True)],
            intro="These run with your rights (or in the project's sandbox) when the task is "
            "checked. Allowing one lets this project run that exact command from now on, "
            "unless you work in supervised mode.",
            document=chr(10).join(line.replace("**", "") for line in request_lines(requests)),
        )
        if self.ctx.prompts.form(dialog) != "allow":
            return
        self.ctx.run_async(
            "Run checks", lambda: self.app.allow_task(task_id), lambda _detail: self._after()
        )

    def _refuse(self) -> None:
        task_id = self._need_task()
        if self.ctx.prompts.confirm("Refuse", "Refuse the command? The task is blocked."):
            self.ctx.run_async(
                "Refuse command",
                lambda: self.app.refuse_task(task_id),
                lambda _detail: self._after(),
            )

    def _roll_back(self) -> None:
        task_id = self._need_task()
        plan = self.app.plan_rollback(task_id)
        dialog = FormDialog(
            f"Roll back '{plan.target.title}'",
            actions=[Action("rollback", "Roll back", primary=True)],
            intro="This undoes accepted work on Foreman's own branch.",
            document=rollback_text(plan),
        )
        if self.ctx.prompts.form(dialog) != "rollback":
            return
        self.app.roll_back(task_id)
        self.ctx.say("Rolled back")
        self._after()

    def _retry(self) -> None:
        self.app.retry_task(self._need_task())
        self._after()

    def _cancel(self) -> None:
        task_id = self._need_task()
        title = self.app.task_detail(task_id).task.title
        if self.ctx.prompts.confirm("Cancel task", f"Cancel '{title}'? This cannot be undone."):
            self.app.cancel_task(task_id)
            self._after()
