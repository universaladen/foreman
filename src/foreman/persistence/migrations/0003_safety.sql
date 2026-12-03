-- Questions put to the user, and a chain of digests over the event log.

CREATE TABLE approvals (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects (id),
    task_id TEXT,
    run_id TEXT,
    status TEXT NOT NULL,
    command TEXT NOT NULL,
    data TEXT NOT NULL
);

CREATE INDEX approvals_by_command ON approvals (project_id, command, status);
CREATE INDEX approvals_by_status ON approvals (status);

-- Each digest covers the event and the digest before it, so changing or removing an
-- earlier event is detectable.
CREATE TABLE event_chain (
    seq INTEGER PRIMARY KEY,
    digest TEXT NOT NULL
);

CREATE TRIGGER event_chain_no_update BEFORE UPDATE ON event_chain
BEGIN
    SELECT RAISE(ABORT, 'the event chain cannot be changed');
END;

CREATE TRIGGER event_chain_no_delete BEFORE DELETE ON event_chain
BEGIN
    SELECT RAISE(ABORT, 'the event chain cannot be deleted');
END;
