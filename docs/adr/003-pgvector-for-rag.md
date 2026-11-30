# ADR-003: pgvector for the RAG knowledge corpus

## Status
Accepted

## Context
The Reasoning Engine's RAG layer needs a vector store for runbooks,
verified historical incidents, and (stubbed in v1) security advisories.
Options: a dedicated vector database (Chroma, Weaviate, Pinecone) or
the `pgvector` extension on the Postgres instance already used for the
canonical `incidents`/`incident_events`/`k8s_resource_events` tables.

## Decision
Use `pgvector` on the existing Postgres instance. No separate vector
database.

## Consequences
- One fewer moving part to operate and back up for a solo build.
- Embeddings live next to the canonical records they describe
  (`incidents`, `knowledge_corpus`), simplifying provenance queries
  (e.g. "which knowledge_version was retrieved for trial X").
- pgvector's ANN performance is adequate at the corpus sizes expected
  in v1 (hand-authored runbooks + a modest number of verified
  historical incidents) — this may need revisiting if the corpus grows
  substantially in Phase 2.

## Implementation status (T18, 2026-11-30)
The runbook corpus is now stored in Postgres. Verified incidents were stored first, as the incident memory
(ADR-011, `incident_cases`, migration 0004); the runbooks are `knowledge_chunks` (migration 0005). The table this
ADR called `knowledge_corpus` was never built under that name.

- **What is stored.** One row per chunk per `knowledge_version`, with a `vector(256)` embedding made by the
  worker's embedder (`hashing-v1`, unchanged). `python -m incidentgpt.rag.ingest` loads it.
- **What the worker uses.** `INCIDENTGPT_KNOWLEDGE_STORE=memory` (the default) reads the files into memory as
  before; `postgres` searches the table. If the table is empty the worker warns and uses the files, so a forgotten
  ingest costs the database ranking, not the runbooks. A parity test holds `PgKnowledgeIndex` to the same chunks,
  order and scores as the in-memory index over the real corpus.
- **Immutability is enforced by the ingest, not by the database.** An edited chunk under an already-ingested
  `knowledge_version` is refused and nothing is written (exit 3); the edit is published by raising the version, and
  the old version stays because stored diagnoses cite it. Someone with SQL access can still change a row, as with
  `incident_cases`, except that table also has a guard trigger and this one does not.
- **The newest ingested version of each (source type, category) is the one searched.** To go back to earlier
  text, publish it under a new, higher version; re-ingesting the old version is a no-op.
- **Score.** The inner product, equal to cosine similarity for the unit-length vectors the embedder makes, and 0
  (not NaN, as pgvector's cosine operator gives) for the all-zero vector of an empty query.
- **No vector index yet.** The corpus is tens of rows and every search ranks all of them. Add an HNSW index when it
  is thousands.
- **Retrieval quality is unchanged.** The embedder is lexical hashing (it matches "OOMKilled", not "out of
  memory"). Moving the ranking into Postgres changes where it happens, not how well it matches; a semantic
  embedder would be a new embedder name and a new `knowledge_version`, and the table keeps both side by side.
