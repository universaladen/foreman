"""Project memory: what is worth remembering, and what to recall for a task.

Memory is read by models, so it is treated like any other untrusted text: it is shown
as information, labelled with how far it can be trusted, and limited in size. Entries
a model merely proposed are never recalled until you approve them.
"""

import re
from collections.abc import Collection
from datetime import timedelta

from foreman.domain.base import ProjectId, RunId, utc_now
from foreman.domain.evidence import DiffReport
from foreman.domain.memory import (
    ENTRY_BODY_LIMIT,
    ENTRY_TITLE_LIMIT,
    MemoryEntry,
    MemoryHit,
    MemoryKind,
    MemoryOrigin,
    TrustLevel,
)
from foreman.domain.project import Objective
from foreman.domain.run import TaskRun
from foreman.domain.task import Task
from foreman.persistence.session import Session

_WORD = re.compile(r"[A-Za-z][A-Za-z0-9_]{2,}")
_QUERY_WORDS = 16
_STOP_TEXT = """
a about above after again all also an and any are as at be because been before being both
but by can did do does done each few for from further had has have having her here him his how
into its just more most not now off once only other our out over own same she should some such
than that the their them then there these they this those through too under until use uses
used using very was were what when where which while who whom why will with would you
your task tasks file files add make new need needs
"""
_STOP_WORDS = frozenset(re.split(r"\s+", _STOP_TEXT.strip()))
_TRUST_WEIGHT = {TrustLevel.APPROVED: 1.5, TrustLevel.VERIFIED: 1.0}
_LISTING_WEIGHT = 0.5
_SNIPPET = 700
_SUMMARY_IN_NOTE = 2000
_PATHS_IN_NOTE = 25
_CANDIDATES = 30


def query_words(text: str) -> list[str]:
    """The distinctive words of ``text``, in order of first appearance."""
    seen: list[str] = []
    for word in _WORD.findall(text.lower()):
        if word not in _STOP_WORDS and word not in seen:
            seen.append(word)
    return seen[:_QUERY_WORDS]


def match_expression(words: Collection[str]) -> str:
    """An FTS5 expression for any of ``words``. Words are quoted, so they cannot be syntax."""
    return " OR ".join(f'"{word}"' for word in words if word.isalnum() or "_" in word)


def _overlap(words: Collection[str], entry: MemoryEntry) -> int:
    """How many of ``words`` the entry uses, allowing endings to differ."""
    text = f"{entry.title} {entry.body} {' '.join(entry.tags)}".lower()
    return sum(1 for word in words if word[: max(4, min(len(word), 5))] in text)


def _weight(entry: MemoryEntry, *, listing: bool = False) -> float:
    age = (utc_now() - entry.created_at) / timedelta(days=1)
    freshness = 0.5 + 0.5 / (1 + max(age, 0) / 90)
    trust = _TRUST_WEIGHT.get(entry.trust, _LISTING_WEIGHT if listing else 0.0)
    return trust * freshness


def _scored(words: Collection[str], hit: MemoryHit, *, listing: bool = False) -> MemoryHit:
    """Mostly how much of the question the entry covers; FTS5's own score only breaks ties.

    FTS5's score is close to zero on a small project, so it cannot be the main signal.
    """
    covered = _overlap(words, hit.entry) / max(len(words), 1)
    return MemoryHit(
        entry=hit.entry, score=(covered + 0.05 * hit.score) * _weight(hit.entry, listing=listing)
    )


def search(
    session: Session, project_id: ProjectId, text: str, *, limit: int = 10
) -> list[MemoryHit]:
    """Notes matching ``text``, best first, including ones not yet approved.

    This is for people looking. What an agent is given comes from :func:`recall`.
    """
    words = query_words(text)
    found = session.search_memory(project_id, match_expression(words), limit=_CANDIDATES)
    scored = [_scored(words, hit, listing=True) for hit in found]
    return sorted(scored, key=lambda hit: hit.score, reverse=True)[:limit]


def recall(
    session: Session,
    project_id: ProjectId,
    text: str,
    *,
    budget_chars: int,
    max_entries: int,
    exclude_runs: Collection[RunId] = (),
) -> list[MemoryHit]:
    """The entries most relevant to ``text`` that fit within the budget.

    An entry must share at least two of the question's words (one, if it has only one),
    so a single common word does not drag in unrelated notes.
    """
    words = query_words(text)
    if not words:
        return []
    needed = min(2, len(words))
    ranked = []
    for hit in session.search_memory(project_id, match_expression(words), limit=_CANDIDATES):
        entry = hit.entry
        if entry.trust not in _TRUST_WEIGHT or entry.source_run_id in exclude_runs:
            continue
        if _overlap(words, entry) < needed:
            continue
        ranked.append(_scored(words, hit))
    ranked.sort(key=lambda found: found.score, reverse=True)
    chosen: list[MemoryHit] = []
    spent = 0
    for hit in ranked:
        cost = len(hit.entry.title) + min(len(hit.entry.body), _SNIPPET)
        if len(chosen) >= max_entries or spent + cost > budget_chars:
            continue
        chosen.append(hit)
        spent += cost
    return chosen


def for_prompt(hits: Collection[MemoryHit]) -> tuple[tuple[str, str], ...]:
    """Recalled entries as (heading, text), saying where each came from."""
    shown = []
    for hit in hits:
        entry = hit.entry
        source = (
            "you approved this" if entry.trust is TrustLevel.APPROVED else "recorded by Foreman"
        )
        body = entry.body.strip()
        if len(body) > _SNIPPET:
            body = body[:_SNIPPET].rstrip() + " ..."
        shown.append((f"{entry.kind.value}, {source}: {entry.title}", body))
    return tuple(shown)


def _clip(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[: limit - 4].rstrip() + " ..."


def note_for_accepted_task(
    task: Task, run: TaskRun, diff: DiffReport | None, objective: str
) -> MemoryEntry:
    """A history note for work that passed its checks and was accepted.

    The facts (task, agent, files) come from what Foreman observed. The agent's own
    words are included and labelled as such.
    """
    changed = diff.changed_paths if diff else ()
    lines = [
        f"Accepted work by the {task.agent} agent on the objective: {_clip(objective, 300)}",
        task.description.strip(),
    ]
    if changed:
        shown = ", ".join(changed[:_PATHS_IN_NOTE])
        extra = (
            f" (and {len(changed) - _PATHS_IN_NOTE} more)" if len(changed) > _PATHS_IN_NOTE else ""
        )
        lines.append(f"Files changed: {shown}{extra}")
    elif not task.writes_files:
        lines.append("Read-only task: no files changed.")
    if run.summary.strip():
        lines.append("The agent reported: " + _clip(run.summary, _SUMMARY_IN_NOTE))
    return MemoryEntry(
        project_id=task.project_id,
        kind=MemoryKind.HISTORY,
        title=_clip(task.title, ENTRY_TITLE_LIMIT),
        body=_clip("\n".join(lines), ENTRY_BODY_LIMIT),
        origin=MemoryOrigin.SYSTEM,
        source_run_id=run.id,
        trust=TrustLevel.VERIFIED,
        tags=frozenset(
            {task.agent, *(path.rsplit("/", 1)[-1] for path in changed[:_PATHS_IN_NOTE])}
        ),
    )


def note_for_finished_objective(objective: Objective, tasks: list[Task]) -> MemoryEntry:
    """A deterministic summary: what the objective was and which tasks delivered it."""
    done = "\n".join(f"- {task.title} ({task.agent})" for task in tasks)
    return MemoryEntry(
        project_id=objective.project_id,
        kind=MemoryKind.OBJECTIVE,
        title=_clip(f"Completed: {objective.text}", ENTRY_TITLE_LIMIT),
        body=_clip(f"All {len(tasks)} tasks were accepted.\n{done}", ENTRY_BODY_LIMIT),
        origin=MemoryOrigin.SYSTEM,
        trust=TrustLevel.VERIFIED,
        tags=frozenset({task.agent for task in tasks}),
    )
