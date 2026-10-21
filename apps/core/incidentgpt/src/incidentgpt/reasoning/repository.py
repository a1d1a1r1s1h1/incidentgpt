"""Where shadow reasoning results live: `incident_events`, never the incident row.

A shadow result is what the LLM said about an incident, recorded next to the pipeline's real
diagnosis without touching it (ADR-007). It is an event, not a column, for three reasons: events
are already the pipeline's append-only audit trail; every run is kept, with a time; and the
incident's `diagnosis` column is read by `triage.pipeline_stage`, so a result written there
would change an incident's stage and could be mistaken for the diagnosis.

Nothing here writes to `incidents`.
"""
from __future__ import annotations

from typing import Any

import psycopg
from psycopg.rows import dict_row

from incidentgpt.detector import repository as detector_repository

SHADOW_EVENT = "reasoning_shadow"
SHADOW_FAILED_EVENT = "reasoning_shadow_failed"
# After this many failed attempts the worker leaves the incident alone, rather than retrying a
# prompt that keeps failing every few seconds for ever.
MAX_FAILURES = 2
# Enrichment is "converged" after its last scheduled tick (see context.enrichment).
CONVERGED_TICKS = 4


def list_eligible(
    conn: psycopg.Connection,
    *,
    lookback_minutes: int,
    limit: int = 5,
    converged_ticks: int = CONVERGED_TICKS,
) -> list[dict[str, Any]]:
    """Converged incidents with no shadow result yet, newest first.

    Eligible means: every enrichment tick has run, a correlation result and an evidence summary
    exist, it was detected within the lookback window (so switching the worker on does not start by
    reasoning about the whole history), it has no `reasoning_shadow` event, and fewer than
    MAX_FAILURES `reasoning_shadow_failed` events.
    """
    with conn.cursor(row_factory=dict_row) as cursor:
        cursor.execute(
            """
            SELECT i.incident_id, i.scope, i.evidence_summary, i.correlation_result,
                   i.enrichment_ticks, i.detected_at
            FROM incidents i
            WHERE i.enrichment_ticks >= %(ticks)s
              AND i.correlation_result IS NOT NULL
              AND i.evidence_summary IS NOT NULL
              AND i.detected_at > now() - make_interval(mins => %(minutes)s)
              AND NOT EXISTS (
                    SELECT 1 FROM incident_events e
                    WHERE e.incident_id = i.incident_id AND e.event_type = %(done)s)
              AND (SELECT count(*) FROM incident_events e
                   WHERE e.incident_id = i.incident_id AND e.event_type = %(failed)s) < %(max_failures)s
            ORDER BY i.detected_at DESC
            LIMIT %(limit)s
            """,
            {
                "ticks": converged_ticks,
                "minutes": lookback_minutes,
                "done": SHADOW_EVENT,
                "failed": SHADOW_FAILED_EVENT,
                "max_failures": MAX_FAILURES,
                "limit": limit,
            },
        )
        return cursor.fetchall()


def record_shadow(conn: psycopg.Connection, incident_id: Any, payload: dict[str, Any]) -> None:
    """Append one shadow result. The caller commits."""
    detector_repository.append_event(
        conn, incident_id, SHADOW_EVENT, actor_type="system", actor_id="reasoning-shadow", payload=payload
    )


def record_failure(conn: psycopg.Connection, incident_id: Any, payload: dict[str, Any]) -> None:
    """Append one failed attempt. The caller commits."""
    detector_repository.append_event(
        conn,
        incident_id,
        SHADOW_FAILED_EVENT,
        actor_type="system",
        actor_id="reasoning-shadow",
        payload=payload,
    )


def latest_shadow(conn: psycopg.Connection, incident_id: Any) -> dict[str, Any] | None:
    """The newest shadow result for an incident, or None if there is none."""
    with conn.cursor(row_factory=dict_row) as cursor:
        cursor.execute(
            """
            SELECT event_id, occurred_at, payload
            FROM incident_events
            WHERE incident_id = %s AND event_type = %s
            ORDER BY event_id DESC
            LIMIT 1
            """,
            (str(incident_id), SHADOW_EVENT),
        )
        return cursor.fetchone()
