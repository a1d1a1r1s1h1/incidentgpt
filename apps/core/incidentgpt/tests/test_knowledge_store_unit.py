"""The parts of the Postgres knowledge store that need no database (T18, ADR-003).

The runbook corpus used to live only in memory (`KnowledgeIndex` over `load_corpus`). It can now also live in
Postgres (`knowledge_chunks`, pgvector), loaded by `python -m incidentgpt.rag.ingest` and read by
`PgKnowledgeIndex`. What is pinned here: the shared two-path `retrieve()` that both indexes use, how the worker
chooses its store, and how the ingest command refuses bad input before it touches a database. The behaviour
against a real Postgres, including parity with the in-memory index, is in test_knowledge_store.py.
"""
from __future__ import annotations

import pathlib

import pytest
from incidentgpt.rag import ingest, retrieval
from incidentgpt.rag.corpus import KnowledgeChunk
from incidentgpt.rag.embeddings import HashingEmbedder, vector_literal
from incidentgpt.reasoning import shadow


def test_a_vector_literal_is_pgvector_text_with_float32_safe_precision():
    # 9 significant digits round-trip a float32, which is what the `vector` type stores.
    assert vector_literal([0.5, -1.0, 1 / 3]) == "[0.5,-1,0.333333333]"


# --- the shared two-path retrieve() ---------------------------------------------------------------------------


def _chunk(chunk_id: str, category: str) -> KnowledgeChunk:
    return KnowledgeChunk(chunk_id, "runbook", category, "v1", f"heading {chunk_id}", f"text {chunk_id}")


class RecordingIndex(retrieval.RankedIndex):
    """Ranks a fixed list best-first and records every (categories, limit) it is asked for."""

    def __init__(self, ranked: list[tuple[float, KnowledgeChunk]]) -> None:
        super().__init__(HashingEmbedder())
        self.ranked = ranked
        self.calls: list[tuple[set[str] | None, int]] = []

    def _ranked(self, query_vector, categories, limit):
        self.calls.append((categories, limit))
        pool = [(s, c) for s, c in self.ranked if categories is None or c.failure_category in categories]
        return pool[:limit]


def _eight_chunks() -> list[tuple[float, KnowledgeChunk]]:
    # c0..c4 are in category "a"; c5..c7 are not. Best score first.
    return [(1.0 - i / 10, _chunk(f"c{i}", "a" if i < 5 else "b")) for i in range(8)]


def test_the_global_search_asks_for_enough_candidates_to_survive_de_duplication():
    index = RecordingIndex(_eight_chunks())

    index.retrieve("q", categories=["a"], hypothesis_limit=4, global_limit=2)

    # Four guided hits are set aside, so the global ranking must offer 4 + 2 for two of them to be new.
    assert index.calls == [({"a"}, 4), (None, 6)]


def test_without_categories_only_the_global_path_runs():
    index = RecordingIndex(_eight_chunks())

    results = index.retrieve("q", categories=None, hypothesis_limit=4, global_limit=2)

    assert index.calls == [(None, 2)]
    assert [(r.chunk.chunk_id, r.path) for r in results] == [("c0", "global_fallback"), ("c1", "global_fallback")]


def test_a_chunk_found_by_both_paths_is_returned_once_as_hypothesis_guided():
    index = RecordingIndex(_eight_chunks())

    results = index.retrieve("q", categories=["a"], hypothesis_limit=4, global_limit=2)

    assert [(r.chunk.chunk_id, r.path) for r in results] == [
        ("c0", "hypothesis_guided"),
        ("c1", "hypothesis_guided"),
        ("c2", "hypothesis_guided"),
        ("c3", "hypothesis_guided"),
        ("c4", "global_fallback"),
        ("c5", "global_fallback"),
    ]


# --- which store the worker uses ----------------------------------------------------------------------------------


def test_the_knowledge_store_defaults_to_the_on_disk_corpus():
    assert shadow.settings_from_env({}).knowledge_store == "memory"


def test_the_knowledge_store_can_be_postgres():
    settings = shadow.settings_from_env({"INCIDENTGPT_KNOWLEDGE_STORE": " Postgres "})

    assert settings.knowledge_store == "postgres"


def test_an_unknown_knowledge_store_is_refused_not_ignored():
    # Unlike the reasoning mode (a typo means off), a typo here would silently serve the wrong corpus.
    with pytest.raises(ValueError, match="INCIDENTGPT_KNOWLEDGE_STORE"):
        shadow.settings_from_env({"INCIDENTGPT_KNOWLEDGE_STORE": "pgvector"})


def test_the_postgres_store_needs_a_way_to_connect():
    settings = shadow.settings_from_env({"INCIDENTGPT_KNOWLEDGE_STORE": "postgres"})

    with pytest.raises(ValueError, match="connection"):
        shadow.build_index(settings)


# --- the ingest command refuses bad input before it connects -----------------------------------------------------


def test_the_ingest_command_needs_a_database_url(capsys):
    assert ingest.main(["--dry-run"], env={}) == 2
    assert "DATABASE_URL" in capsys.readouterr().err


def test_the_ingest_command_needs_a_knowledge_directory(tmp_path, capsys):
    env = {"DATABASE_URL": "postgresql://nobody@127.0.0.1:1/none"}

    assert ingest.main(["--knowledge-dir", str(tmp_path / "missing")], env=env) == 2
    assert "missing" in capsys.readouterr().err


def test_a_chunk_without_a_knowledge_version_stops_the_command_before_it_connects(tmp_path, capsys):
    runbook = tmp_path / "memory_exhaustion" / "runbook.md"
    runbook.parent.mkdir()
    runbook.write_text(
        "---\nfailure_category: memory_exhaustion\nsource_type: runbook\n---\n# Title\n## Symptoms\nOOMKilled.\n",
        encoding="utf-8",
    )
    # The URL could not be connected to: reaching the database would fail differently (and slowly).
    env = {"DATABASE_URL": "postgresql://nobody@127.0.0.1:1/none"}

    assert ingest.main(["--knowledge-dir", str(tmp_path)], env=env) == 2
    assert "runbook:memory_exhaustion:0" in capsys.readouterr().err


def test_the_default_knowledge_directory_is_the_one_the_worker_reads():
    assert ingest.DEFAULT_KNOWLEDGE_DIR == shadow.Settings().knowledge_dir == pathlib.Path("knowledge/runbooks")
