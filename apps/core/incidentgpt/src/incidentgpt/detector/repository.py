"""Postgres access for incidents / incident_events -- kept separate
from service.py's orchestration logic so the SQL is in one place.
"""
from __future__ import annotations

import datetime
import json
import uuid
from typing import Any

import psycopg
from psycopg.rows import dict_row


def find_open_incident_by_fingerprint(conn: psycopg.Connection, fingerprint: str) -> uuid.UUID | None:
    row = conn.execute(
        "SELECT incident_id FROM incidents WHERE fingerprint = %s AND status = 'open' LIMIT 1",
        (fingerprint,),
    ).fetchone()
    return row[0] if row else None


def create_incident(
    conn: psycopg.Connection, fingerprint: str, detected_at: datetime.datetime
) -> uuid.UUID:
    row = conn.execute(
        "INSERT INTO incidents (status, detected_at, fingerprint) "
        "VALUES ('open', %s, %s) RETURNING incident_id",
        (detected_at, fingerprint),
    ).fetchone()
    return row[0]


def update_scope(conn: psycopg.Connection, incident_id: uuid.UUID, scope: dict[str, Any]) -> None:
    conn.execute(
        "UPDATE incidents SET scope = %s, updated_at = now() WHERE incident_id = %s",
        (json.dumps(scope), incident_id),
    )


def append_event(
    conn: psycopg.Connection,
    incident_id: uuid.UUID,
    event_type: str,
    actor_type: str,
    payload: dict[str, Any] | None = None,
) -> None:
    conn.execute(
        "INSERT INTO incident_events (incident_id, event_type, actor_type, payload) "
        "VALUES (%s, %s, %s, %s)",
        (incident_id, event_type, actor_type, json.dumps(payload or {})),
    )


def list_incidents(conn: psycopg.Connection, limit: int = 100) -> list[dict[str, Any]]:
    """Newest first, with just enough to render a list row."""
    with conn.cursor(row_factory=dict_row) as cursor:
        cursor.execute(
            """
            SELECT incident_id, fingerprint, status, detected_at, enrichment_ticks,
                   scope->>'deployment' AS workload,
                   correlation_result->>'top_category' AS diagnosis,
                   correlation_result->>'top_score' AS top_score,
                   correlation_result->>'decision' AS decision,
                   correlation_result->>'correlation_version' AS pipeline_version,
                   remediation_plan
            FROM incidents
            ORDER BY detected_at DESC
            LIMIT %s
            """,
            (limit,),
        )
        return cursor.fetchall()


def get_incident(conn: psycopg.Connection, incident_id: str) -> dict[str, Any] | None:
    with conn.cursor(row_factory=dict_row) as cursor:
        cursor.execute(
            """
            SELECT incident_id, fingerprint, status, detected_at, enrichment_ticks,
                   scope, evidence_summary, correlation_result, evidence_pointers,
                   evidence_snapshot_id, diagnosis, remediation_plan, remediation_outcome
            FROM incidents
            WHERE incident_id = %s
            """,
            (incident_id,),
        )
        return cursor.fetchone()
