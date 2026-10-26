"""Where shadow reasoning results live: `incident_events`, never the incident row.

A shadow result is what the LLM said about an incident, recorded next to the pipeline's real
diagnosis without touching it (ADR-007). It is an event, not a column, for three reasons: events
are already the pipeline's append-only audit trail; every run is kept, with a time; and the
incident's `diagnosis` column is read by `triage.pipeline_stage`, so a result written there
would change an incident's stage and could be mistaken for the diagnosis.

Nothing here writes to `incidents`.
"""
from __future__ import annotations

import datetime
import json
from typing import Any

import psycopg
from psycopg.rows import dict_row

from incidentgpt.detector import repository as detector_repository
from incidentgpt.remediation import repository as remediation_repository

SHADOW_EVENT = "reasoning_shadow"
SHADOW_FAILED_EVENT = "reasoning_shadow_failed"
# ai mode (ADR-010): the audit events for a diagnosis written into `incidents.diagnosis`.
DIAGNOSED_EVENT = "diagnosed"
FALLBACK_EVENT = "diagnosis_fallback"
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
    writes_diagnosis: bool = False,
) -> list[dict[str, Any]]:
    """Converged incidents the worker has not finished with, newest first.

    Eligible means: every enrichment tick has run, a correlation result and an evidence summary
    exist, it was detected within the lookback window (so switching the worker on does not start by
    reasoning about the whole history), and fewer than MAX_FAILURES `reasoning_shadow_failed` events.
    In shadow mode it also has no `reasoning_shadow` event yet. In ai mode (`writes_diagnosis`) the
    question is instead whether it has a diagnosis yet, so an incident reasoned about earlier in shadow
    mode is still eligible, and one that Core already settled to the rules is not. Each row carries
    `failures`, the failed attempts so far.
    """
    if writes_diagnosis:
        unfinished = "AND i.diagnosis IS NULL"
    else:
        unfinished = """AND NOT EXISTS (
                    SELECT 1 FROM incident_events e
                    WHERE e.incident_id = i.incident_id AND e.event_type = %(done)s)"""
    params: dict[str, Any] = {
        "ticks": converged_ticks,
        "minutes": lookback_minutes,
        "failed": SHADOW_FAILED_EVENT,
        "max_failures": MAX_FAILURES,
        "limit": limit,
    }
    if not writes_diagnosis:
        params["done"] = SHADOW_EVENT
    with conn.cursor(row_factory=dict_row) as cursor:
        cursor.execute(
            f"""
            SELECT i.incident_id, i.scope, i.evidence_summary, i.correlation_result,
                   i.enrichment_ticks, i.detected_at,
                   (SELECT count(*) FROM incident_events e
                    WHERE e.incident_id = i.incident_id AND e.event_type = %(failed)s) AS failures
            FROM incidents i
            WHERE i.enrichment_ticks >= %(ticks)s
              AND i.correlation_result IS NOT NULL
              AND i.evidence_summary IS NOT NULL
              AND i.detected_at > now() - make_interval(mins => %(minutes)s)
              {unfinished}
              AND (SELECT count(*) FROM incident_events e
                   WHERE e.incident_id = i.incident_id AND e.event_type = %(failed)s) < %(max_failures)s
            ORDER BY i.detected_at DESC
            LIMIT %(limit)s
            """,
            params,
        )
        return cursor.fetchall()


def list_unanswered(
    conn: psycopg.Connection,
    *,
    now: datetime.datetime,
    deadline_seconds: int,
    lookback_minutes: int,
    converged_ticks: int = CONVERGED_TICKS,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Incidents with no diagnosis that nothing is going to answer (ADR-010), newest first.

    Two kinds. Past the deadline: converged (its last enrichment tick ran) `deadline_seconds` ago or
    more, measured from that tick's `correlated` event, or from detection if the event is missing, so a
    row of an older shape cannot wait for ever. And history: detected longer ago than the worker's
    lookback plus the deadline, whatever state it reached, because the worker will never look at it.
    """
    with conn.cursor(row_factory=dict_row) as cursor:
        cursor.execute(
            """
            SELECT i.incident_id, i.scope, i.evidence_summary, i.correlation_result,
                   i.detected_at, i.enrichment_ticks
            FROM incidents i
            LEFT JOIN LATERAL (
                SELECT e.occurred_at FROM incident_events e
                WHERE e.incident_id = i.incident_id
                  AND e.event_type = 'correlated'
                  AND (e.payload->>'tick')::int = %(ticks)s
                ORDER BY e.event_id DESC
                LIMIT 1
            ) converged ON true
            WHERE i.diagnosis IS NULL
              AND (
                    (i.enrichment_ticks >= %(ticks)s
                     AND COALESCE(converged.occurred_at, i.detected_at)
                         < %(now)s - make_interval(secs => %(deadline)s))
                 OR i.detected_at
                     < %(now)s - make_interval(mins => %(lookback)s, secs => %(deadline)s)
              )
            ORDER BY i.detected_at DESC
            LIMIT %(limit)s
            """,
            {
                "now": now,
                "ticks": converged_ticks,
                "deadline": deadline_seconds,
                "lookback": lookback_minutes,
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


def record_ai_diagnosis(
    conn: psycopg.Connection, incident_id: Any, record: dict[str, Any], plan: dict[str, Any]
) -> bool:
    """Write the diagnosis (ADR-010), then make the stored plan the one it calls for.

    The first write wins: `WHERE diagnosis IS NULL`, so a late answer, or a worker and Core's settle
    racing, can never change a diagnosis a person may already be looking at. Returns whether this call
    wrote it. The plan is rewritten, or cleared, only while nobody has acted on the incident
    (`remediation_repository.sync_plan_to_diagnosis`). The caller commits.
    """
    cursor = conn.execute(
        "UPDATE incidents SET diagnosis = %s, updated_at = now() "
        "WHERE incident_id = %s AND diagnosis IS NULL",
        (json.dumps(record), incident_id),
    )
    if cursor.rowcount == 0:
        return False
    detector_repository.append_event(
        conn,
        incident_id,
        FALLBACK_EVENT if record.get("status") == "fallback" else DIAGNOSED_EVENT,
        actor_type="system",
        actor_id="reasoning-ai",
        payload=record,
    )
    remediation_repository.sync_plan_to_diagnosis(conn, incident_id, plan)
    return True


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
