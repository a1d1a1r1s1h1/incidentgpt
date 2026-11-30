-- The runbook corpus in Postgres (T18, ADR-003): one row per chunk per knowledge_version, with its vector, so
-- retrieval can rank in pgvector instead of in the worker's memory.
--
-- Additive: nothing existing is altered, so ignoring this table (INCIDENTGPT_KNOWLEDGE_STORE=memory, the
-- default) is a complete rollback. Loaded by `python -m incidentgpt.rag.ingest`.
--
-- A published version is never rewritten: the primary key is (chunk_id, knowledge_version), the ingest inserts
-- with ON CONFLICT DO NOTHING and refuses a chunk whose content differs from what is stored under the same
-- version (it must be published as a new version). That rule lives in the ingest, not in the database: someone
-- with SQL access can still change a row. Old versions stay, because a stored diagnosis cites the version that
-- informed it; the version searched is the newest ingested per (source_type, failure_category).
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE knowledge_chunks (
    chunk_id TEXT NOT NULL,
    knowledge_version TEXT NOT NULL,
    source_type TEXT NOT NULL,
    -- Null for knowledge that belongs to no failure category.
    failure_category TEXT,
    heading TEXT NOT NULL,
    text TEXT NOT NULL,
    source_path TEXT,
    -- sha256 over embedder name, source type, category, heading and text: how the ingest tells "unchanged" from
    -- "edited without a new version".
    content_hash TEXT NOT NULL,
    -- Vectors from different embedders are not comparable, so a search only sees its own embedder's rows.
    embedder TEXT NOT NULL,
    embedding vector(256) NOT NULL,
    ingested_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (chunk_id, knowledge_version)
);

-- No vector index: the corpus is tens of rows and every search ranks all of them. Add an HNSW index when it is
-- thousands.
