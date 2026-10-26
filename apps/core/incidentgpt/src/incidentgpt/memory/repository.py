"""The SQL for incident cases and the pattern rollup (ADR-011).

Everything here is a plain statement on a connection the caller owns; none of it commits. The rollup
(`incident_patterns`, `incident_pattern_actions`) is updated as each case is written, so "seen N times, this
fix worked M of N" is a key lookup however many incidents accumulate. `occurrences` counts incidents; the
per-action counters count attempts, so an incident that failed and was then fixed is one occurrence and two
attempts.
"""
from __future__ import annotations

from collections.abc import Iterator, Sequence
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from incidentgpt.memory.cases import UNDIAGNOSED, CaseRecord

CASE_WRITE_FAILED_EVENT = "case_write_failed"
# A concluding event whose case failed to write is retried after this long, not on every enrichment pass: a
# permanent fault would otherwise append a `case_write_failed` event every few seconds, for ever.
RETRY_AFTER_MINUTES = 10


def vector_text(embedding: Sequence[float]) -> str:
    """The pgvector text form, '[0.1,0.2,...]'."""
    return "[" + ",".join(f"{value:.6f}" for value in embedding) + "]"


def insert_case(conn: psycopg.Connection, record: CaseRecord) -> bool:
    """Write the case. Returns False when it already existed (a case is written once, whatever calls this)."""
    cursor = conn.execute(
        "INSERT INTO incident_cases (case_id, incident_id, source_event_id, namespace, workload, "
        "diagnosed_as, diagnosis_source, model, outcome, action, detected_at, concluded_at, "
        "time_to_first_diagnosis_s, time_to_resolution_s, evidence_digest, timeline, summary, embedding, "
        "embedder, schema_version) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::vector, %s, %s) "
        "ON CONFLICT DO NOTHING",
        (
            record.case_id,
            record.incident_id,
            record.source_event_id,
            record.namespace,
            record.workload,
            record.diagnosed_as,
            record.diagnosis_source,
            record.model,
            record.outcome,
            record.action,
            record.detected_at,
            record.concluded_at,
            record.time_to_first_diagnosis_s,
            record.time_to_resolution_s,
            Jsonb(record.evidence_digest),
            Jsonb(record.timeline),
            record.summary,
            vector_text(record.embedding),
            record.embedder,
            record.schema_version,
        ),
    )
    return cursor.rowcount == 1


CASE_SELECT = """
    SELECT case_id, incident_id, source_event_id, namespace, workload, diagnosed_as, diagnosis_source,
           model, outcome, action, detected_at, concluded_at, time_to_first_diagnosis_s,
           time_to_resolution_s, evidence_digest, timeline, summary, embedding::text AS embedding,
           embedder, schema_version, confirmation, confirmed_as, reviewed, lesson, disputed, dispute_reason
    FROM incident_cases
"""
EXPORT_BATCH = 200


def all_cases(conn: psycopg.Connection) -> Iterator[dict[str, Any]]:
    """Every case, oldest first, streamed from the database in batches (a server-side cursor), so an export
    of a large history never holds it all in memory."""
    with conn.cursor(name="export_cases", row_factory=dict_row) as cursor:
        cursor.itersize = EXPORT_BATCH
        cursor.execute(CASE_SELECT + " ORDER BY concluded_at, case_id")
        yield from cursor


def first_case_for_incident(conn: psycopg.Connection, incident_id: str, case_id: str) -> bool:
    """True when this is the incident's only case so far: the one that counts as a new occurrence."""
    row = conn.execute(
        "SELECT NOT EXISTS (SELECT 1 FROM incident_cases WHERE incident_id = %s AND case_id <> %s)",
        (incident_id, case_id),
    ).fetchone()
    return bool(row and row[0])


def upsert_pattern(conn: psycopg.Connection, record: CaseRecord, *, first_for_incident: bool) -> None:
    """Fold one case into the rollup. Called once per case, when it was newly written."""
    category = record.diagnosed_as or UNDIAGNOSED
    conn.execute(
        "INSERT INTO incident_patterns (namespace, workload, category, occurrences, first_seen, last_seen) "
        "VALUES (%s, %s, %s, %s, %s, %s) "
        "ON CONFLICT (namespace, workload, category) DO UPDATE SET "
        "occurrences = incident_patterns.occurrences + EXCLUDED.occurrences, "
        "first_seen = LEAST(incident_patterns.first_seen, EXCLUDED.first_seen), "
        "last_seen = GREATEST(incident_patterns.last_seen, EXCLUDED.last_seen)",
        (
            record.namespace,
            record.workload,
            category,
            1 if first_for_incident else 0,
            record.detected_at,
            record.concluded_at,
        ),
    )
    verified = record.outcome == "verified"
    conn.execute(
        "INSERT INTO incident_pattern_actions "
        "(namespace, workload, category, action, verified, not_verified, resolve_seconds_sum) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s) "
        "ON CONFLICT (namespace, workload, category, action) DO UPDATE SET "
        "verified = incident_pattern_actions.verified + EXCLUDED.verified, "
        "not_verified = incident_pattern_actions.not_verified + EXCLUDED.not_verified, "
        "resolve_seconds_sum = incident_pattern_actions.resolve_seconds_sum + EXCLUDED.resolve_seconds_sum",
        (
            record.namespace,
            record.workload,
            category,
            record.action or "none",
            1 if verified else 0,
            0 if verified else 1,
            (record.time_to_resolution_s or 0.0) if verified else 0.0,
        ),
    )


def missing_concluding_events(
    conn: psycopg.Connection, limit: int = 200, *, include_backed_off: bool = False
) -> list[dict[str, Any]]:
    """Concluding events (a rejection, a verification, an execution that did not apply) with no case.

    The expected answer is none. An event whose case failed to write recently is left out until the retry
    delay has passed, unless `include_backed_off`, which is the honest count for a health check.
    """
    backoff = (
        ""
        if include_backed_off
        else f"""
          AND NOT EXISTS (
                SELECT 1 FROM incident_events f
                WHERE f.incident_id = e.incident_id
                  AND f.event_type = '{CASE_WRITE_FAILED_EVENT}'
                  AND f.payload->>'source_event_id' = e.event_id::text
                  AND f.occurred_at > now() - interval '{RETRY_AFTER_MINUTES} minutes')"""
    )
    with conn.cursor(row_factory=dict_row) as cursor:
        cursor.execute(
            f"""
            SELECT e.event_id, e.incident_id, e.event_type
            FROM incident_events e
            WHERE (e.event_type IN ('rejected', 'verified')
                   OR (e.event_type = 'remediation_executed'
                       AND COALESCE((e.payload->>'applied')::boolean, false) = false))
              AND NOT EXISTS (
                    SELECT 1 FROM incident_cases c
                    WHERE c.incident_id = e.incident_id AND c.source_event_id = e.event_id)
              {backoff}
            ORDER BY e.event_id
            LIMIT %s
            """,
            (limit,),
        )
        return cursor.fetchall()
