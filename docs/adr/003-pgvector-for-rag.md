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
