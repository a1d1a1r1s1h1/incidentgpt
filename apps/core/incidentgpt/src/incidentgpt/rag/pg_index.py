"""The runbook corpus ranked by Postgres (T18, ADR-003).

`PgKnowledgeIndex` answers the same question as the in-memory `KnowledgeIndex` -- which chunks to show the model
for this query -- from the `knowledge_chunks` table (migration 0005), ranking with pgvector. The two-path logic is
shared (`RankedIndex.retrieve`); only the ranking differs, and the parity tests hold the two to the same answer.

What a search sees: for each (source type, failure category) the version ingested most recently, and only vectors
made by this index's embedder (vectors from different embedders are not comparable). Older versions stay in the
table, because a stored diagnosis cites the version that informed it, but they are not searched.

The score is the inner product, as in the in-memory index. The embedder's vectors have unit length (or are all
zeros for an empty query), so it is the cosine similarity, and unlike pgvector's cosine operator it is a plain 0
for a zero vector instead of NaN. Ties are broken by chunk id in byte order, to match Python's sort.
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

import psycopg

from incidentgpt.rag.corpus import KnowledgeChunk
from incidentgpt.rag.embeddings import EmbeddingProvider, vector_literal
from incidentgpt.rag.retrieval import RankedIndex

# The newest ingested version for each (source type, category); NULL and '' categories are one group.
_LATEST = """
SELECT DISTINCT ON (source_type, COALESCE(failure_category, ''))
       source_type, COALESCE(failure_category, '') AS category_key, knowledge_version
  FROM knowledge_chunks
 WHERE embedder = %(embedder)s
 ORDER BY source_type, COALESCE(failure_category, ''), ingested_at DESC, knowledge_version DESC
"""

# The chunks a search can return: those of the latest versions, made by this embedder.
_SEARCHABLE = """
  FROM knowledge_chunks k
  JOIN latest l ON l.source_type = k.source_type
               AND l.category_key = COALESCE(k.failure_category, '')
               AND l.knowledge_version = k.knowledge_version
 WHERE k.embedder = %(embedder)s
"""

_RANK = (
    "WITH latest AS (" + _LATEST + ")\n"
    "SELECT k.chunk_id, k.source_type, k.failure_category, k.knowledge_version, k.heading, k.text, k.source_path,\n"
    "       -(k.embedding <#> %(query)s::vector) AS score\n"
    + _SEARCHABLE
    + "   AND (%(categories)s::text[] IS NULL OR k.failure_category = ANY (%(categories)s::text[]))\n"
    ' ORDER BY k.embedding <#> %(query)s::vector, k.chunk_id COLLATE "C"\n'
    " LIMIT %(limit)s"
)

_COUNT = "WITH latest AS (" + _LATEST + ")\nSELECT count(*)\n" + _SEARCHABLE


class PgKnowledgeIndex(RankedIndex):
    def __init__(self, connect: Callable[[], psycopg.Connection], embedder: EmbeddingProvider) -> None:
        super().__init__(embedder)
        self._connect = connect

    def _rows(self, sql: str, params: dict[str, Any]) -> list[tuple[Any, ...]]:
        # A short-lived connection per call: the worker polls for ever, and one that sits open between incidents
        # would be a stale connection after a database restart. Retrieval happens once per incident.
        with self._connect() as conn:
            return conn.execute(sql, params).fetchall()

    def _ranked(
        self, query_vector: list[float], categories: set[str] | None, limit: int
    ) -> list[tuple[float, KnowledgeChunk]]:
        rows = self._rows(
            _RANK,
            {
                "embedder": self.embedder.name,
                "query": vector_literal(query_vector),
                "categories": None if categories is None else sorted(categories),
                "limit": limit,
            },
        )
        return [
            (
                float(score),
                KnowledgeChunk(
                    chunk_id=chunk_id,
                    source_type=source_type,
                    failure_category=failure_category,
                    knowledge_version=knowledge_version,
                    heading=heading,
                    text=text,
                    metadata={} if source_path is None else {"path": source_path},
                ),
            )
            for chunk_id, source_type, failure_category, knowledge_version, heading, text, source_path, score in rows
        ]

    def count(self) -> int:
        """How many chunks a search can return (the latest versions, this embedder's)."""
        return int(self._rows(_COUNT, {"embedder": self.embedder.name})[0][0])
