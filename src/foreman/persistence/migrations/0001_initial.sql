-- Each table keeps the validated record as JSON in "data". Other columns exist
-- only to be queried or constrained, and are written from the same record.

CREATE TABLE projects (
    id        TEXT PRIMARY KEY,
    root_path TEXT NOT NULL UNIQUE COLLATE NOCASE,
    data      TEXT NOT NULL
) STRICT;

CREATE TABLE objectives (
    id         TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects (id),
    data       TEXT NOT NULL
) STRICT;

CREATE TABLE tasks (
    id           TEXT PRIMARY KEY,
    project_id   TEXT NOT NULL REFERENCES projects (id),
    objective_id TEXT NOT NULL REFERENCES objectives (id),
    position     INTEGER NOT NULL,
    status       TEXT NOT NULL,
    data         TEXT NOT NULL
) STRICT;

CREATE INDEX tasks_by_objective ON tasks (objective_id, position);
CREATE INDEX tasks_by_status ON tasks (status);

CREATE TABLE runs (
    id      TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks (id),
    attempt INTEGER NOT NULL,
    data    TEXT NOT NULL,
    UNIQUE (task_id, attempt)
) STRICT;

CREATE TABLE evidence (
    seq    INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES runs (id),
    kind   TEXT NOT NULL CHECK (kind IN ('check', 'diff', 'review', 'sign_off')),
    data   TEXT NOT NULL
) STRICT;

CREATE INDEX evidence_by_run ON evidence (run_id, seq);

CREATE TABLE events (
    seq        INTEGER PRIMARY KEY AUTOINCREMENT,
    id         TEXT NOT NULL UNIQUE,
    type       TEXT NOT NULL,
    project_id TEXT,
    task_id    TEXT,
    run_id     TEXT,
    data       TEXT NOT NULL
) STRICT;

CREATE INDEX events_by_task ON events (task_id, seq);

-- The event log and the evidence are records of fact: add only.
CREATE TRIGGER events_no_update BEFORE UPDATE ON events
BEGIN
    SELECT RAISE (ABORT, 'events are append-only');
END;

CREATE TRIGGER events_no_delete BEFORE DELETE ON events
BEGIN
    SELECT RAISE (ABORT, 'events are append-only');
END;

CREATE TRIGGER evidence_no_update BEFORE UPDATE ON evidence
BEGIN
    SELECT RAISE (ABORT, 'evidence is append-only');
END;

CREATE TRIGGER evidence_no_delete BEFORE DELETE ON evidence
BEGIN
    SELECT RAISE (ABORT, 'evidence is append-only');
END;
