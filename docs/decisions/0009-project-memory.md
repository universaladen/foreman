# 0009: Memory is kept by Foreman, from what it observed

Status: accepted, 2026-12-02

## Decision

- Notes live in the same SQLite database, with an FTS5 index written in the same transaction as the note.
- Foreman writes the notes, in the transaction that accepts a task, so a note exists only for work that passed its checks and review. Summaries are assembled from recorded facts, not written by a model.
- Recall is by shared words, scored mainly by how much of the task a note covers. FTS5's own relevance score is close to zero on a small project, so it only breaks ties. No embeddings are used.
- Recall is limited to verified and approved notes, within a character budget, and shown to the model as information.
- Agents cannot yet write notes. A model-proposed note would stay held back until you approve it; the trust levels exist for that.
- Notes may be edited or forgotten (unlike events and evidence).

## Consequences

- Cheap, explainable and auditable: each run logs the notes it was given.
- A note phrased with different words from the task will not be found. Embeddings could fix this later but add a model dependency and make recall harder to explain.
- Accepted agent text is repeated to later agents. It is labelled, and you can remove it.
