"""Loads the runbook corpus into Postgres (T18, ADR-003).

    DATABASE_URL=... python -m incidentgpt.rag.ingest [--knowledge-dir DIR] [--dry-run]

Reads the runbooks the way the worker does (`load_corpus`), embeds each chunk with the worker's embedder and
inserts what is not stored yet into `knowledge_chunks` (migration 0005). Run it from the repository root, or give
--knowledge-dir.

It is safe to run again and again. A chunk already stored with the same content is skipped. A chunk whose content
differs from what is stored under the same `knowledge_version` is a conflict: the run refuses, lists the chunk ids
and writes nothing at all, because a published version is what stored diagnoses cite. Publish an edit by raising
`knowledge_version` in the runbook's front matter; the old version stays in the table and the new one is searched.
(To go back to an earlier text, publish it under a new, higher version too: the newest ingested one is searched.)

    --dry-run   report what would be written (and any conflict), write nothing

Exit codes: 0 done, 2 configuration (no DATABASE_URL, no runbooks, a chunk with no knowledge_version),
3 conflict.
"""
from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import os
import pathlib
import sys
from collections.abc import Mapping, Sequence

import psycopg

from incidentgpt.rag.corpus import KnowledgeChunk, load_corpus
from incidentgpt.rag.embeddings import EmbeddingProvider, HashingEmbedder, vector_literal

DEFAULT_KNOWLEDGE_DIR = pathlib.Path("knowledge/runbooks")
KNOWLEDGE_DIR_ENV = "INCIDENTGPT_KNOWLEDGE_DIR"

_INSERT = (
    "INSERT INTO knowledge_chunks (chunk_id, knowledge_version, source_type, failure_category, heading, text, "
    "source_path, content_hash, embedder, embedding) "
    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::vector) "
    "ON CONFLICT (chunk_id, knowledge_version) DO NOTHING"
)


class IngestError(Exception):
    def __init__(self, message: str, chunk_ids: list[str]) -> None:
        super().__init__(message)
        self.chunk_ids = chunk_ids


class MissingVersion(IngestError):
    """A chunk has no knowledge_version, so nothing could say which revision of the corpus informed an answer."""


class IngestConflict(IngestError):
    """A chunk differs from what is stored under the same knowledge_version."""


@dataclasses.dataclass(frozen=True)
class IngestReport:
    new: int  # written (or, in a dry run, that would be)
    unchanged: int
    dry_run: bool


def content_hash(chunk: KnowledgeChunk, embedder: EmbeddingProvider) -> str:
    """What makes a chunk "the same": the embedder, its source type and category, its heading and its text."""
    payload = json.dumps(
        [embedder.name, chunk.source_type, chunk.failure_category, chunk.heading, chunk.text], ensure_ascii=False
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def unversioned(chunks: Sequence[KnowledgeChunk]) -> list[str]:
    return [chunk.chunk_id for chunk in chunks if not chunk.knowledge_version]


def ingest_chunks(
    conn: psycopg.Connection,
    chunks: Sequence[KnowledgeChunk],
    embedder: EmbeddingProvider,
    *,
    dry_run: bool = False,
) -> IngestReport:
    """Store what is new, skip what is unchanged, refuse (writing nothing) what conflicts. Commits on success."""
    missing = unversioned(chunks)
    if missing:
        raise MissingVersion(f"{len(missing)} chunk(s) have no knowledge_version", missing)

    stored = {
        (chunk_id, version): digest
        for chunk_id, version, digest in conn.execute(
            "SELECT chunk_id, knowledge_version, content_hash FROM knowledge_chunks WHERE chunk_id = ANY (%s)",
            ([chunk.chunk_id for chunk in chunks],),
        )
    }
    new: list[tuple[KnowledgeChunk, str]] = []
    unchanged = 0
    conflicts: list[str] = []
    for chunk in chunks:
        digest = content_hash(chunk, embedder)
        known = stored.get((chunk.chunk_id, str(chunk.knowledge_version)))
        if known is None:
            new.append((chunk, digest))
        elif known == digest:
            unchanged += 1
        else:
            conflicts.append(chunk.chunk_id)
    if conflicts:
        conn.rollback()
        raise IngestConflict(
            f"{len(conflicts)} chunk(s) differ from what is stored under the same knowledge_version", conflicts
        )
    if dry_run or not new:
        conn.rollback()  # ends the read-only transaction
        return IngestReport(len(new), unchanged, dry_run)

    with conn.cursor() as cursor:
        cursor.executemany(
            _INSERT,
            [
                (
                    chunk.chunk_id,
                    chunk.knowledge_version,
                    chunk.source_type,
                    chunk.failure_category,
                    chunk.heading,
                    chunk.text,
                    chunk.metadata.get("path"),
                    digest,
                    embedder.name,
                    vector_literal(embedder.embed(chunk.embedding_text())),
                )
                for chunk, digest in new
            ],
        )
    conn.commit()
    return IngestReport(len(new), unchanged, False)


def _listed(chunk_ids: list[str], shown: int = 10) -> str:
    text = ", ".join(chunk_ids[:shown])
    return text + (f", and {len(chunk_ids) - shown} more" if len(chunk_ids) > shown else "")


def main(argv: list[str] | None = None, env: Mapping[str, str] | None = None) -> int:
    env = os.environ if env is None else env
    parser = argparse.ArgumentParser(
        prog="python -m incidentgpt.rag.ingest", description="Load the runbook corpus into Postgres (T18)."
    )
    parser.add_argument(
        "--knowledge-dir",
        type=pathlib.Path,
        help=f"runbook corpus root (default: ${KNOWLEDGE_DIR_ENV}, else {DEFAULT_KNOWLEDGE_DIR})",
    )
    parser.add_argument("--dry-run", action="store_true", help="report what would be written, write nothing")
    args = parser.parse_args(argv)

    database_url = env.get("DATABASE_URL")
    if not database_url:
        print("DATABASE_URL is not set.", file=sys.stderr)
        return 2
    directory = args.knowledge_dir or pathlib.Path(env.get(KNOWLEDGE_DIR_ENV) or DEFAULT_KNOWLEDGE_DIR)
    if not directory.is_dir():
        print(
            f"Knowledge directory {directory} not found (run from the repository root, or pass --knowledge-dir).",
            file=sys.stderr,
        )
        return 2
    chunks = load_corpus(directory)
    if not chunks:
        print(f"No runbooks under {directory} (expected <category>/runbook.md).", file=sys.stderr)
        return 2
    missing = unversioned(chunks)
    if missing:
        print(
            f"{len(missing)} chunk(s) have no knowledge_version in their runbook's front matter "
            f"({_listed(missing)}). Nothing was written.",
            file=sys.stderr,
        )
        return 2

    try:
        with psycopg.connect(database_url) as conn:
            report = ingest_chunks(conn, chunks, HashingEmbedder(), dry_run=args.dry_run)
    except IngestConflict as conflict:
        print(
            f"Refusing to change published knowledge: {len(conflict.chunk_ids)} chunk(s) differ from what was "
            f"ingested under the same knowledge_version ({_listed(conflict.chunk_ids)}). Nothing was written. "
            "Raise knowledge_version in the runbook's front matter to publish the edit as a new version.",
            file=sys.stderr,
        )
        return 3
    print(f"{report.new} new, {report.unchanged} unchanged" + (" (dry run: nothing written)" if report.dry_run else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
