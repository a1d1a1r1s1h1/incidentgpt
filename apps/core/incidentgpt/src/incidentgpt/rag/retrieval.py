"""Two-path retrieval: hypothesis-guided plus a global fallback.

Filtering retrieval to the correlation engine's leading categories
makes the returned knowledge relevant -- but if correlation is wrong,
a filtered-only search guarantees the model never sees the runbook it
needed, and correlation errors become self-reinforcing. So a smaller
number of globally-ranked chunks are always included regardless of
category, which is also what gives propose_new a real chance of being
exercised rather than being a theoretical option.

Ranking is pure and operates on an in-memory index, so retrieval
quality is testable without a database or a live model.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from incidentgpt.rag.corpus import KnowledgeChunk
from incidentgpt.rag.embeddings import EmbeddingProvider, cosine_similarity

HYPOTHESIS_GUIDED_LIMIT = 4
GLOBAL_FALLBACK_LIMIT = 2


@dataclass
class RetrievedChunk:
    chunk: KnowledgeChunk
    score: float
    path: str  # "hypothesis_guided" or "global_fallback"


class RankedIndex:
    """The two-path retrieval, over any store that can rank its chunks best-first against a query vector.

    A store implements `_ranked` and nothing else: the in-memory `KnowledgeIndex` here, and `PgKnowledgeIndex`
    (rag/pg_index.py), which asks Postgres. Both therefore make the same choices about which chunks are
    returned and under which path."""

    def __init__(self, embedder: EmbeddingProvider) -> None:
        self.embedder = embedder

    def _ranked(
        self, query_vector: list[float], categories: set[str] | None, limit: int
    ) -> list[tuple[float, KnowledgeChunk]]:
        """The best `limit` chunks (all of them when `categories` is None, else only those categories),
        highest score first, ties by chunk id."""
        raise NotImplementedError

    def retrieve(
        self,
        query: str,
        categories: list[str] | None = None,
        hypothesis_limit: int = HYPOTHESIS_GUIDED_LIMIT,
        global_limit: int = GLOBAL_FALLBACK_LIMIT,
    ) -> list[RetrievedChunk]:
        query_vector = self.embedder.embed(query)
        results: list[RetrievedChunk] = []
        seen: set[str] = set()

        if categories:
            for score, chunk in self._ranked(query_vector, set(categories), hypothesis_limit):
                results.append(RetrievedChunk(chunk, score, "hypothesis_guided"))
                seen.add(chunk.chunk_id)

        # The result is topped up to this many, so the global ranking must offer that many: at most as many of
        # them are already taken by the guided path as there are results so far.
        target = (hypothesis_limit if categories else 0) + global_limit
        for score, chunk in self._ranked(query_vector, None, target):
            if len(results) >= target:
                break
            if chunk.chunk_id in seen:
                continue
            results.append(RetrievedChunk(chunk, score, "global_fallback"))
            seen.add(chunk.chunk_id)

        return results


class KnowledgeIndex(RankedIndex):
    def __init__(self, chunks: list[KnowledgeChunk], embedder: EmbeddingProvider) -> None:
        super().__init__(embedder)
        self.chunks = chunks
        self.vectors = [embedder.embed(chunk.embedding_text()) for chunk in chunks]

    def _ranked(
        self, query_vector: list[float], categories: set[str] | None, limit: int
    ) -> list[tuple[float, KnowledgeChunk]]:
        scored = []
        for chunk, vector in zip(self.chunks, self.vectors):
            if categories is not None and chunk.failure_category not in categories:
                continue
            scored.append((cosine_similarity(query_vector, vector), chunk))
        scored.sort(key=lambda item: (-item[0], item[1].chunk_id))
        return scored[:limit]


def build_query(
    evidence_summary: dict[str, Any] | None, correlation_result: dict[str, Any] | None
) -> str:
    """The query is built from the evidence, not from the leading
    hypothesis, so the text being matched is not itself biased toward
    what correlation already concluded."""
    parts: list[str] = []
    for name, feature in sorted((evidence_summary or {}).items()):
        if name == "log_excerpts":
            continue  # raw log text is for the AI to read, not for the runbook search to match on
        value = (feature or {}).get("value")
        if value in (None, False, 0):
            continue
        parts.append(f"{name} {value}")
    for hypothesis in (correlation_result or {}).get("hypotheses") or []:
        for signal in hypothesis.get("signals") or []:
            parts.append(signal["name"])
    return " ".join(parts)


def leading_categories(
    correlation_result: dict[str, Any] | None, limit: int = 2
) -> list[str]:
    hypotheses = (correlation_result or {}).get("hypotheses") or []
    scoring = [h for h in hypotheses if (h.get("hypothesis_score") or 0) > 0]
    return [h["category"] for h in scoring[:limit]]


def format_for_prompt(results: list[RetrievedChunk]) -> str:
    if not results:
        return "(no operational knowledge retrieved)"
    lines = []
    for item in results:
        chunk = item.chunk
        lines.append(
            f"### {chunk.failure_category or 'general'} - {chunk.heading} "
            f"[{item.path}, {chunk.chunk_id}, version {chunk.knowledge_version}]"
        )
        lines.append(chunk.text)
        lines.append("")
    return "\n".join(lines).strip()
