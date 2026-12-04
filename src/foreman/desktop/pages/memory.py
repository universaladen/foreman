"""Memory: what Foreman remembers about a project, searchable."""

from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLineEdit, QTextEdit, QVBoxLayout

from foreman.desktop.context import Context, NeedsFirstError
from foreman.desktop.format import day_and_clock
from foreman.desktop.forms import Action, Choice, FormDialog, Text
from foreman.desktop.pages.base import Page
from foreman.desktop.widgets import fill, muted, section, selected_key, table
from foreman.domain.memory import MemoryEntry, MemoryKind
from foreman.security.display import clean

ALL = "All kinds"
_ADDABLE = ("decision", "architecture", "lesson", "bug")
_KIND_NAMES = {
    MemoryKind.DECISION: "Technical decision",
    MemoryKind.ARCHITECTURE: "Architecture",
    MemoryKind.HISTORY: "Development history",
    MemoryKind.OBJECTIVE: "Objective",
    MemoryKind.LESSON: "Lesson",
    MemoryKind.BUG: "Bug",
    MemoryKind.CONVERSATION_SUMMARY: "Conversation summary",
}


class MemoryPage(Page):
    key = "memory"
    advanced = True
    title = "Memory"
    summary = (
        "What Foreman remembers about each project. Notes matching a task are given to its agent."
    )

    def __init__(self, ctx: Context) -> None:
        super().__init__(ctx)
        self._filling = False

        self.project = QComboBox()
        ctx.controls.register("memory.project", self.project)
        self.project.currentIndexChanged.connect(ctx.guard(self._reload))
        self.kind = QComboBox()
        self.kind.addItems([ALL, *(_KIND_NAMES[k] for k in MemoryKind)])
        ctx.controls.register("memory.kind", self.kind)
        self.kind.currentIndexChanged.connect(ctx.guard(self._reload))
        self.query = QLineEdit()
        self.query.setPlaceholderText("Search this project's notes")
        self.query.setMinimumWidth(240)
        self.query.returnPressed.connect(ctx.guard(self._reload))
        self.toolbar.addWidget(ctx.button("memory.add", "Add note...", self._add, primary=True))
        filters = QHBoxLayout()
        filters.setSpacing(8)
        filters.addWidget(self.project)
        filters.addWidget(self.kind)
        filters.addWidget(self.query, 1)
        filters.addWidget(ctx.button("memory.search", "Search", self._reload))
        self.body.addLayout(filters)

        columns = QHBoxLayout()
        columns.setSpacing(18)
        left, right = QVBoxLayout(), QVBoxLayout()
        self.notes = table(["Note", "Kind", "Trust", "Recorded"], stretch=0)
        self.notes.itemSelectionChanged.connect(ctx.guard(self._show))
        left.addWidget(self.notes, 1)
        right.addWidget(section("Note"))
        self.detail = QTextEdit()
        self.detail.setReadOnly(True)
        right.addWidget(self.detail, 1)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(ctx.button("memory.approve", "Approve", self._approve))
        row.addWidget(ctx.button("memory.forget", "Forget", self._forget))
        right.addLayout(row)
        right.addWidget(
            muted(
                "Foreman records accepted work itself. Notes you add are marked as yours and "
                "rank first. Matching is by shared words, not meaning."
            )
        )
        columns.addLayout(left, 3)
        columns.addLayout(right, 2)
        self.body.addLayout(columns, 1)
        self._found: dict[str, MemoryEntry] = {}

    # What is shown

    def refresh(self) -> None:
        keep = self.project.currentText()
        self._filling = True
        self.project.clear()
        self.project.addItems([p.name for p in self.app.projects()])
        index = self.project.findText(keep)
        self.project.setCurrentIndex(max(index, 0))
        self._filling = False
        self._reload()

    def _reload(self) -> None:
        if self._filling:
            return
        name = self.project.currentText()
        if not name:
            self._found = {}
            fill(self.notes, [])
            self.detail.setPlainText("Add a project first.")
            return
        text = self.query.text().strip()
        if text:
            entries = [hit.entry for hit in self.app.memory.search(name, text, limit=50)]
        else:
            entries = self.app.memory.entries(name, limit=200)
        wanted = self.kind.currentText()
        if wanted != ALL:
            entries = [e for e in entries if _KIND_NAMES[e.kind] == wanted]
        self._found = {e.id: e for e in entries}
        fill(
            self.notes,
            [
                (e.id, [e.title, _KIND_NAMES[e.kind], e.trust.value, day_and_clock(e.created_at)])
                for e in entries
            ],
            first=True,
        )
        self._show()

    def _show(self) -> None:
        entry = self._found.get(selected_key(self.notes) or "")
        if entry is None:
            self.detail.setPlainText("Select a note.")
            return
        origin = {"user": "you", "system": "Foreman, from accepted work", "agent": "an agent"}
        lines = [
            f"## {entry.title}",
            f"{_KIND_NAMES[entry.kind]} | {entry.trust.value} | from {origin[entry.origin.value]}",
            "",
            entry.body,
        ]
        if entry.tags:
            lines += ["", "Tags: " + ", ".join(sorted(entry.tags))]
        self.detail.setMarkdown(clean("\n".join(lines)))

    # What you can do

    def _add(self) -> None:
        name = self.project.currentText()
        if not name:
            raise NeedsFirstError("Add a project first.")
        dialog = FormDialog(
            "Add a note",
            [
                Choice("kind", "Kind", _ADDABLE, "decision"),
                Text("title", "Title"),
                Text("body", "Details", multiline=True),
            ],
            [Action("add", "Remember this", primary=True)],
            intro="Every future task on this project that matches the note is told about it.",
        )
        if self.ctx.prompts.form(dialog) != "add":
            return
        self.app.memory.add(name, dialog.text("kind"), dialog.text("title"), dialog.text("body"))
        self._reload()

    def _need_note(self) -> MemoryEntry:
        entry = self._found.get(selected_key(self.notes) or "")
        if entry is None:
            raise NeedsFirstError("Select a note first.")
        return entry

    def _approve(self) -> None:
        self.app.memory.approve(self._need_note().id)
        self._reload()

    def _forget(self) -> None:
        entry = self._need_note()
        if self.ctx.prompts.confirm(
            "Forget note", f"Forget '{entry.title}'? This cannot be undone."
        ):
            self.app.memory.forget(entry.id)
            self._reload()
