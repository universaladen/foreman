"""Look after what Foreman remembers about a project."""

from collections.abc import Callable

from foreman.core import memory
from foreman.domain.base import MemoryId
from foreman.domain.errors import ConflictError
from foreman.domain.memory import (
    MemoryEntry,
    MemoryHit,
    MemoryKind,
    MemoryOrigin,
    TrustLevel,
)
from foreman.domain.project import Project
from foreman.persistence.database import Database
from foreman.security.redaction import Redactor

ProjectFinder = Callable[[str], Project]

_USER_KINDS = (
    MemoryKind.ARCHITECTURE,
    MemoryKind.DECISION,
    MemoryKind.LESSON,
    MemoryKind.BUG,
)


class MemoryService:
    def __init__(self, database: Database, redactor: Redactor, find_project: ProjectFinder) -> None:
        self._database = database
        self._redactor = redactor
        self._find_project = find_project

    def add(self, project: str, kind: str, title: str, body: str) -> MemoryEntry:
        """Record something you want every future task on the project to know."""
        try:
            parsed = MemoryKind(kind)
        except ValueError:
            raise ConflictError(
                "kind must be one of: " + ", ".join(k.value for k in _USER_KINDS)
            ) from None
        if parsed not in _USER_KINDS:
            raise ConflictError("kind must be one of: " + ", ".join(k.value for k in _USER_KINDS))
        found = self._find_project(project)
        entry = MemoryEntry(
            project_id=found.id,
            kind=parsed,
            title=self._redactor.redact_text(title.strip()) or "untitled",
            body=self._redactor.redact_text(body.strip()) or "(no details)",
            origin=MemoryOrigin.USER,
            trust=TrustLevel.APPROVED,
        )
        with self._database.transaction() as session:
            session.add_memory(entry)
        return entry

    def entries(self, project: str, limit: int = 50) -> list[MemoryEntry]:
        found = self._find_project(project)
        with self._database.read() as session:
            return session.memories(found.id, limit=limit)

    def search(self, project: str, question: str, limit: int = 10) -> list[MemoryHit]:
        """What would be recalled for this question, best first."""
        found = self._find_project(project)
        with self._database.read() as session:
            return memory.search(session, found.id, question, limit=limit)

    def show(self, reference: str) -> MemoryEntry:
        with self._database.read() as session:
            return session.memory(MemoryId(session.resolve_id("memory", reference)))

    def approve(self, reference: str) -> MemoryEntry:
        """Confirm an entry is right. Approved entries rank higher and are always eligible."""
        with self._database.transaction() as session:
            entry = session.memory(MemoryId(session.resolve_id("memory", reference)))
            approved = entry.evolve(trust=TrustLevel.APPROVED)
            session.save_memory(approved)
        return approved

    def forget(self, reference: str) -> MemoryEntry:
        with self._database.transaction() as session:
            entry = session.memory(MemoryId(session.resolve_id("memory", reference)))
            session.forget_memory(entry.id)
        return entry
