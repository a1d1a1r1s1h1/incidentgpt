"""The Postgres knowledge store (T18, ADR-003, migration 0005), against a real Postgres with pgvector.

What is pinned here: the table's shape; that the ingest is idempotent and never rewrites a published version (a
changed chunk under the same `knowledge_version` is a conflict, not an overwrite); that a new version is added
beside the old one and the newest is the one searched; and, above all, that `PgKnowledgeIndex` returns what the
in-memory `KnowledgeIndex` returns over the real corpus (same chunks, same order, same scores), so moving the
runbooks into Postgres cannot change what the model is shown.
"""
from __future__ import annotations

import dataclasses
import logging
import os
import pathlib
import shutil

import psycopg
import pytest
from incidentgpt.rag import ingest
from incidentgpt.rag.corpus import KnowledgeChunk, load_corpus
from incidentgpt.rag.embeddings import HashingEmbedder
from incidentgpt.rag.pg_index import PgKnowledgeIndex
from incidentgpt.rag.retrieval import KnowledgeIndex
from incidentgpt.reasoning import shadow
from psycopg.conninfo import make_conninfo

pytestmark = pytest.mark.db

RUNBOOKS = pathlib.Path(__file__).resolve().parents[4] / "knowledge" / "runbooks"
COLUMNS = {
    "chunk_id",
    "knowledge_version",
    "source_type",
    "failure_category",
    "heading",
    "text",
    "source_path",
    "content_hash",
    "embedder",
    "embedding",
    "ingested_at",
}


class OtherEmbedder(HashingEmbedder):
    name = "hashing-v2"


@pytest.fixture
def db_url(scratch_db) -> str:
    """A URL for the scratch database, for the code under test that opens its own connections."""
    return make_conninfo(os.environ["INCIDENTGPT_TEST_ADMIN_URL"], dbname=scratch_db.info.dbname)


@pytest.fixture
def connect(db_url):
    return lambda: psycopg.connect(db_url)


@pytest.fixture
def chunks() -> list[KnowledgeChunk]:
    return load_corpus(RUNBOOKS)


def stored(conn) -> int:
    return conn.execute("SELECT count(*) FROM knowledge_chunks").fetchone()[0]


def settings_for(store: str):
    return shadow.settings_from_env(
        {"INCIDENTGPT_KNOWLEDGE_STORE": store, "INCIDENTGPT_KNOWLEDGE_DIR": str(RUNBOOKS)}
    )


# --- the table ----------------------------------------------------------------------------------------------------


def test_the_migration_creates_knowledge_chunks_keyed_by_chunk_and_version(scratch_db):
    names = {
        row[0]
        for row in scratch_db.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'knowledge_chunks'"
        )
    }
    embedding_type = scratch_db.execute(
        "SELECT format_type(atttypid, atttypmod) FROM pg_attribute "
        "WHERE attrelid = 'knowledge_chunks'::regclass AND attname = 'embedding'"
    ).fetchone()[0]
    primary_key = {
        row[0]
        for row in scratch_db.execute(
            "SELECT a.attname FROM pg_index i JOIN pg_attribute a "
            "ON a.attrelid = i.indrelid AND a.attnum = ANY (i.indkey) "
            "WHERE i.indrelid = 'knowledge_chunks'::regclass AND i.indisprimary"
        )
    }

    assert names == COLUMNS
    assert embedding_type == "vector(256)"
    assert primary_key == {"chunk_id", "knowledge_version"}


# --- the ingest ---------------------------------------------------------------------------------------------------


def test_ingest_stores_every_chunk_with_its_vector_and_provenance(scratch_db, chunks):
    report = ingest.ingest_chunks(scratch_db, chunks, HashingEmbedder())

    assert (report.new, report.unchanged, report.dry_run) == (len(chunks), 0, False)
    first = chunks[0]
    row = scratch_db.execute(
        "SELECT knowledge_version, source_type, failure_category, heading, text, source_path, embedder, "
        "vector_dims(embedding), length(content_hash) FROM knowledge_chunks WHERE chunk_id = %s",
        (first.chunk_id,),
    ).fetchone()
    assert row == (
        first.knowledge_version,
        first.source_type,
        first.failure_category,
        first.heading,
        first.text,
        first.metadata["path"],
        "hashing-v1",
        256,
        64,
    )
    assert stored(scratch_db) == len(chunks)


def test_ingesting_the_same_corpus_again_changes_nothing(scratch_db, chunks):
    ingest.ingest_chunks(scratch_db, chunks, HashingEmbedder())
    before = scratch_db.execute("SELECT chunk_id, ingested_at FROM knowledge_chunks ORDER BY chunk_id").fetchall()

    second = ingest.ingest_chunks(scratch_db, chunks, HashingEmbedder())

    assert (second.new, second.unchanged) == (0, len(chunks))
    after = scratch_db.execute("SELECT chunk_id, ingested_at FROM knowledge_chunks ORDER BY chunk_id").fetchall()
    assert after == before


def test_changed_text_under_the_same_version_is_a_conflict_and_nothing_is_written(scratch_db, chunks):
    ingest.ingest_chunks(scratch_db, chunks, HashingEmbedder())
    edited = [dataclasses.replace(chunks[0], text=chunks[0].text + "\nAn edit nobody versioned.")]
    brand_new = KnowledgeChunk(
        "runbook:extra:0", "runbook", "memory_exhaustion", "2026.09.1", "New section", "Not in the table yet."
    )

    with pytest.raises(ingest.IngestConflict) as raised:
        ingest.ingest_chunks(scratch_db, edited + chunks[1:] + [brand_new], HashingEmbedder())

    assert raised.value.chunk_ids == [chunks[0].chunk_id]
    # All or nothing: the new chunk beside the conflicting one was not written either.
    assert stored(scratch_db) == len(chunks)


def test_a_different_embedder_under_the_same_version_is_a_conflict(scratch_db, chunks):
    ingest.ingest_chunks(scratch_db, chunks, HashingEmbedder())

    with pytest.raises(ingest.IngestConflict) as raised:
        ingest.ingest_chunks(scratch_db, chunks, OtherEmbedder())

    assert len(raised.value.chunk_ids) == len(chunks)
    assert stored(scratch_db) == len(chunks)


def test_a_new_knowledge_version_is_added_beside_the_old_one(scratch_db, chunks):
    ingest.ingest_chunks(scratch_db, chunks, HashingEmbedder())
    memory = [c for c in chunks if c.failure_category == "memory_exhaustion"]
    bumped = [
        dataclasses.replace(c, knowledge_version="2026.11.1") if c.failure_category == "memory_exhaustion" else c
        for c in chunks
    ]

    report = ingest.ingest_chunks(scratch_db, bumped, HashingEmbedder())

    assert (report.new, report.unchanged) == (len(memory), len(chunks) - len(memory))
    assert stored(scratch_db) == len(chunks) + len(memory)  # the old version stays: it is what old results cite


def test_a_dry_run_reports_what_would_happen_and_writes_nothing(scratch_db, chunks):
    report = ingest.ingest_chunks(scratch_db, chunks, HashingEmbedder(), dry_run=True)

    assert (report.new, report.unchanged, report.dry_run) == (len(chunks), 0, True)
    assert stored(scratch_db) == 0


def test_a_dry_run_still_reports_a_conflict(scratch_db, chunks):
    ingest.ingest_chunks(scratch_db, chunks, HashingEmbedder())
    edited = [dataclasses.replace(chunks[0], heading="Renamed")] + chunks[1:]

    with pytest.raises(ingest.IngestConflict):
        ingest.ingest_chunks(scratch_db, edited, HashingEmbedder(), dry_run=True)


def test_a_chunk_without_a_knowledge_version_is_refused(scratch_db, chunks):
    unversioned = dataclasses.replace(chunks[0], knowledge_version=None)

    with pytest.raises(ingest.MissingVersion) as raised:
        ingest.ingest_chunks(scratch_db, [unversioned] + chunks[1:], HashingEmbedder())

    assert raised.value.chunk_ids == [unversioned.chunk_id]
    assert stored(scratch_db) == 0


# --- retrieval: the same answer as the in-memory index --------------------------------------------------------------

PARITY_QUERIES = [
    pytest.param("container OOMKilled memory working set at limit", ["memory_exhaustion"], id="guided-one-category"),
    pytest.param("cpu throttling latency p99 rising", ["cpu_throttling", "network_latency"], id="guided-two"),
    pytest.param("pods stuck in ImagePullBackOff after a rollout", ["failed_deployment"], id="guided-rollout"),
    pytest.param("downstream dependency connection refused timeout", None, id="global-only"),
    pytest.param("restart count crash loop", ["memory_exhaustion", "failed_deployment"], id="guided-overlap"),
    # With no evidence the engine's query is empty and its vector is all zeros: nothing to rank by, and the
    # answer must still be the same in both stores (ties broken by chunk id).
    pytest.param("", ["dependency_outage"], id="empty-query"),
]


@pytest.mark.parametrize(("query", "categories"), PARITY_QUERIES)
def test_pgvector_returns_what_the_in_memory_index_returns(scratch_db, connect, chunks, query, categories):
    embedder = HashingEmbedder()
    ingest.ingest_chunks(scratch_db, chunks, embedder)

    expected = KnowledgeIndex(chunks, embedder).retrieve(query, categories=categories)
    actual = PgKnowledgeIndex(connect, embedder).retrieve(query, categories=categories)

    assert expected  # the comparison must not be vacuous
    assert [(r.chunk, r.path) for r in actual] == [(r.chunk, r.path) for r in expected]
    for got, want in zip(actual, expected, strict=True):
        assert got.score == pytest.approx(want.score, abs=1e-4)


def test_retrieval_searches_the_newest_version_of_each_category(scratch_db, connect, chunks):
    embedder = HashingEmbedder()
    ingest.ingest_chunks(scratch_db, chunks, embedder)
    bumped = [
        dataclasses.replace(c, knowledge_version="2026.11.1", text=c.text + "\nAdded in 2026.11.1.")
        if c.failure_category == "memory_exhaustion"
        else c
        for c in chunks
    ]
    ingest.ingest_chunks(scratch_db, bumped, embedder)
    index = PgKnowledgeIndex(connect, embedder)

    results = index.retrieve("OOMKilled memory limit", categories=["memory_exhaustion"])

    memory_versions = {r.chunk.knowledge_version for r in results if r.chunk.failure_category == "memory_exhaustion"}
    assert memory_versions == {"2026.11.1"}
    other_versions = {r.chunk.knowledge_version for r in results if r.chunk.failure_category != "memory_exhaustion"}
    assert other_versions <= {c.knowledge_version for c in chunks if c.failure_category != "memory_exhaustion"}
    assert index.count() == len(chunks)  # one version per category, not both


def test_chunks_made_by_another_embedder_are_not_searched(scratch_db, connect, chunks):
    ingest.ingest_chunks(scratch_db, chunks, OtherEmbedder())
    index = PgKnowledgeIndex(connect, HashingEmbedder())

    assert index.retrieve("OOMKilled memory limit", categories=["memory_exhaustion"]) == []
    assert index.count() == 0


# --- the worker chooses the store -------------------------------------------------------------------------------------


def test_the_worker_searches_the_database_when_it_holds_the_corpus(scratch_db, connect, chunks):
    ingest.ingest_chunks(scratch_db, chunks, HashingEmbedder())

    index, count = shadow.build_index(settings_for("postgres"), connect=connect)

    assert isinstance(index, PgKnowledgeIndex)
    assert count == len(chunks)


def test_the_worker_falls_back_to_the_files_when_the_table_is_empty(scratch_db, connect, chunks, caplog):
    with caplog.at_level(logging.WARNING):
        index, count = shadow.build_index(settings_for("postgres"), connect=connect)

    assert isinstance(index, KnowledgeIndex)
    assert count == len(chunks)
    assert "knowledge_chunks is empty" in caplog.text


def test_the_engine_is_built_with_the_database_store(scratch_db, connect, chunks):
    ingest.ingest_chunks(scratch_db, chunks, HashingEmbedder())

    engine, count = shadow.build_engine(settings_for("postgres"), connect=connect)

    assert count == len(chunks)
    assert engine.provider is not None


# --- the command ------------------------------------------------------------------------------------------------------


def test_the_ingest_command_loads_the_corpus_and_reports_it(scratch_db, db_url, chunks, capsys):
    code = ingest.main(["--knowledge-dir", str(RUNBOOKS)], env={"DATABASE_URL": db_url})

    assert code == 0
    assert f"{len(chunks)} new, 0 unchanged" in capsys.readouterr().out
    assert stored(scratch_db) == len(chunks)


def test_the_ingest_command_dry_run_writes_nothing(scratch_db, db_url, chunks, capsys):
    code = ingest.main(["--knowledge-dir", str(RUNBOOKS), "--dry-run"], env={"DATABASE_URL": db_url})

    assert code == 0
    out = capsys.readouterr().out
    assert f"{len(chunks)} new, 0 unchanged" in out
    assert "dry run" in out
    assert stored(scratch_db) == 0


def test_the_ingest_command_exits_3_when_a_published_version_was_edited(scratch_db, db_url, tmp_path, capsys):
    corpus_dir = tmp_path / "runbooks"
    shutil.copytree(RUNBOOKS, corpus_dir)
    env = {"DATABASE_URL": db_url}
    assert ingest.main(["--knowledge-dir", str(corpus_dir)], env=env) == 0
    runbook = corpus_dir / "memory_exhaustion" / "runbook.md"
    runbook.write_text(runbook.read_text(encoding="utf-8") + "\nAn edit nobody versioned.\n", encoding="utf-8")
    capsys.readouterr()

    code = ingest.main(["--knowledge-dir", str(corpus_dir)], env=env)

    assert code == 3
    err = capsys.readouterr().err
    assert "runbook:memory_exhaustion:" in err
    assert "knowledge_version" in err  # says what to do: bump it
