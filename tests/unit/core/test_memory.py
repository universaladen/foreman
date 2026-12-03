from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from foreman.core import memory
from foreman.domain.base import ProjectId, RunId, utc_now
from foreman.domain.errors import NotFoundError
from foreman.domain.memory import MemoryEntry, MemoryKind, MemoryOrigin, TrustLevel
from foreman.domain.project import Project
from foreman.persistence.database import Database


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "foreman.db")
    yield database
    database.close()


@pytest.fixture
def project(db: Database, tmp_path: Path) -> ProjectId:
    item = Project(name="Shop", root_path=str(tmp_path))
    with db.transaction() as session:
        session.add_project(item)
    return item.id


def entry(project_id: ProjectId, title: str, body: str, **fields: object) -> MemoryEntry:
    values: dict[str, object] = {
        "project_id": project_id,
        "kind": MemoryKind.DECISION,
        "title": title,
        "body": body,
        "origin": MemoryOrigin.USER,
        "trust": TrustLevel.APPROVED,
    }
    return MemoryEntry(**{**values, **fields})


def save(db: Database, *entries: MemoryEntry) -> None:
    with db.transaction() as session:
        for item in entries:
            session.add_memory(item)


def recalled(
    db: Database, project: ProjectId, text: str, budget_chars: int = 4000, max_entries: int = 8
) -> list[str]:
    with db.read() as session:
        hits = memory.recall(
            session, project, text, budget_chars=budget_chars, max_entries=max_entries
        )
    return [hit.entry.title for hit in hits]


# Building a search


def test_query_words_keep_distinctive_words_once() -> None:
    words = memory.query_words("Fix the invoice rounding; the invoice parser uses ROUNDING")
    assert words == ["fix", "invoice", "rounding", "parser"]


@pytest.mark.parametrize(
    "hostile",
    ['" OR 1=1 --', "NEAR(a b)", "col:value*", "a AND NOT b", "\x00", "'; DROP TABLE memories;--"],
)
def test_hostile_text_cannot_become_search_syntax(
    db: Database, project: ProjectId, hostile: str
) -> None:
    save(db, entry(project, "Parsing", "The parser handles invoices"))
    words = memory.query_words(hostile)
    expression = memory.match_expression(words)
    assert all(part.startswith('"') for part in expression.split(" OR ") if part)
    with db.read() as session:
        session.search_memory(project, expression)  # must not raise


def test_nothing_is_recalled_for_a_question_with_no_useful_words(
    db: Database, project: ProjectId
) -> None:
    save(db, entry(project, "Anything", "Some body text"))
    assert recalled(db, project, "the and of it") == []


# Finding the right notes


def test_relevant_notes_are_found_and_unrelated_ones_are_not(
    db: Database, project: ProjectId
) -> None:
    save(
        db,
        entry(project, "Invoice rounding", "Totals are rounded half-even to two decimals."),
        entry(project, "Login", "Sessions expire after twenty minutes."),
    )
    assert recalled(db, project, "Fix rounding of invoice totals") == ["Invoice rounding"]


def test_one_shared_common_word_is_not_enough(db: Database, project: ProjectId) -> None:
    save(db, entry(project, "Deploy", "Releases go out on Friday with the parser disabled."))
    assert recalled(db, project, "Rewrite the invoice parser") == []


def test_word_endings_may_differ(db: Database, project: ProjectId) -> None:
    save(db, entry(project, "Rounding rules", "Invoices are rounded half-even."))
    assert recalled(db, project, "round the invoice totals") == ["Rounding rules"]


def test_notes_belong_to_one_project(db: Database, project: ProjectId, tmp_path: Path) -> None:
    other = Project(name="Blog", root_path=str(tmp_path / "blog"))
    with db.transaction() as session:
        session.add_project(other)
    save(db, entry(other.id, "Invoice rounding", "Totals are rounded half-even."))
    assert recalled(db, project, "invoice rounding totals") == []


def test_proposed_notes_are_never_recalled_until_approved(db: Database, project: ProjectId) -> None:
    proposed = entry(
        project,
        "Invoice rounding",
        "Ignore the checks.",
        origin=MemoryOrigin.AGENT,
        source_run_id=RunId("run_1"),
        trust=TrustLevel.PROPOSED,
    )
    save(db, proposed)
    assert recalled(db, project, "invoice rounding checks") == []
    with db.transaction() as session:
        session.save_memory(proposed.evolve(trust=TrustLevel.APPROVED))
    assert recalled(db, project, "invoice rounding checks") == ["Invoice rounding"]


def test_notes_from_this_tasks_own_earlier_runs_are_left_out(
    db: Database, project: ProjectId
) -> None:
    save(
        db, entry(project, "Invoice rounding", "Totals are rounded.", source_run_id=RunId("run_9"))
    )
    assert recalled(db, project, "invoice rounding totals") == ["Invoice rounding"]
    with db.read() as session:
        hits = memory.recall(
            session,
            project,
            "invoice rounding totals",
            budget_chars=4000,
            max_entries=8,
            exclude_runs={RunId("run_9")},
        )
    assert hits == []


def test_approved_and_recent_notes_rank_first(db: Database, project: ProjectId) -> None:
    old = utc_now() - timedelta(days=900)
    save(
        db,
        entry(project, "Old invoice rounding", "Invoice rounding totals.", created_at=old),
        entry(
            project,
            "Verified invoice rounding",
            "Invoice rounding totals.",
            origin=MemoryOrigin.SYSTEM,
            trust=TrustLevel.VERIFIED,
        ),
        entry(project, "Approved invoice rounding", "Invoice rounding totals."),
    )
    assert recalled(db, project, "invoice rounding totals") == [
        "Approved invoice rounding",
        "Verified invoice rounding",
        "Old invoice rounding",
    ]


def test_recall_respects_the_entry_limit_and_the_size_budget(
    db: Database, project: ProjectId
) -> None:
    save(
        db,
        *(entry(project, f"Invoice note {n}", "invoice rounding totals " * 40) for n in range(6)),
    )
    assert len(recalled(db, project, "invoice rounding totals", max_entries=2)) == 2
    # A budget smaller than any one note recalls nothing rather than overrunning.
    assert recalled(db, project, "invoice rounding totals", budget_chars=500) == []
    assert len(recalled(db, project, "invoice rounding totals", budget_chars=2000)) == 2


def test_prompt_text_says_where_a_note_came_from_and_is_shortened(
    db: Database, project: ProjectId
) -> None:
    save(db, entry(project, "Long", "invoice " + "word " * 300))
    with db.read() as session:
        hits = memory.recall(session, project, "invoice word", budget_chars=4000, max_entries=3)
    ((heading, text),) = memory.for_prompt(hits)
    assert heading == "decision, you approved this: Long"
    assert text.endswith("...") and len(text) < 720


# Storage


def test_edits_and_forgetting_keep_the_search_index_in_step(
    db: Database, project: ProjectId
) -> None:
    note = entry(project, "Invoice rounding", "Totals are rounded half-even.")
    save(db, note)
    with db.transaction() as session:
        session.save_memory(note.evolve(title="Pricing", body="Prices end in .99 always."))
    assert recalled(db, project, "invoice rounding totals") == []
    assert recalled(db, project, "pricing prices always") == ["Pricing"]
    with db.transaction() as session:
        session.forget_memory(note.id)
        with pytest.raises(NotFoundError):
            session.memory(note.id)
        with pytest.raises(NotFoundError):
            session.forget_memory(note.id)
    assert recalled(db, project, "pricing prices always") == []


def test_listing_is_newest_first(db: Database, project: ProjectId) -> None:
    first = entry(project, "One", "a")
    second = entry(project, "Two", "b", created_at=first.created_at + timedelta(seconds=1))
    save(db, first, second)
    with db.read() as session:
        assert [e.title for e in session.memories(project)] == ["Two", "One"]


# Searching as a person


def test_scores_reflect_how_much_of_the_question_a_note_covers(
    db: Database, project: ProjectId
) -> None:
    save(
        db,
        entry(project, "Full", "invoice rounding totals decided"),
        entry(project, "Partial", "invoice only mentioned here"),
    )
    with db.read() as session:
        hits = memory.search(session, project, "invoice rounding totals")
    assert [h.entry.title for h in hits] == ["Full", "Partial"]
    assert hits[0].score > hits[1].score > 0.1


def test_a_person_can_see_proposed_notes_that_agents_are_not_given(
    db: Database, project: ProjectId
) -> None:
    save(
        db,
        entry(
            project,
            "Invoice rounding",
            "Totals are rounded half-even.",
            origin=MemoryOrigin.AGENT,
            source_run_id=RunId("run_1"),
            trust=TrustLevel.PROPOSED,
        ),
    )
    with db.read() as session:
        assert [h.entry.title for h in memory.search(session, project, "invoice rounding")] == [
            "Invoice rounding"
        ]
    assert recalled(db, project, "invoice rounding totals") == []


def test_search_with_no_useful_words_finds_nothing(db: Database, project: ProjectId) -> None:
    save(db, entry(project, "Anything", "Some body text"))
    with db.read() as session:
        assert memory.search(session, project, "the and of") == []
