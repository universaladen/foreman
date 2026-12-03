-- Project memory: notes that outlive a single task. Unlike events and evidence these
-- may be corrected or forgotten, so there are no append-only triggers.

CREATE TABLE memories (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects (id),
    kind TEXT NOT NULL,
    trust TEXT NOT NULL,
    source_run_id TEXT,
    created_at TEXT NOT NULL,
    data TEXT NOT NULL
);

CREATE INDEX memories_by_project ON memories (project_id, created_at);

-- Search index. Rows are written alongside the table above in the same transaction.
CREATE VIRTUAL TABLE memory_search USING fts5 (
    title,
    body,
    tags,
    memory_id UNINDEXED,
    tokenize = 'porter unicode61'
);
