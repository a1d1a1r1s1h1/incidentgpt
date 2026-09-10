"""Postgres access for the Context Builder: reading the Kubernetes
resource events that feed evidence extraction, and writing the
evidence summary plus enrichment scheduling state back onto the
incident.

Enrichment scheduling lives in these columns rather than in
per-incident timers so ticks survive a Core restart and a single
worker can drive them all.
"""
from __future__ import annotations

import datetime
import json
import uuid
from typing import Any

import psycopg
from psycopg.rows import dict_row


def fetch_k8s_resource_events(
    conn: psycopg.Connection,
    namespace: str,
    pods: set[str],
    window_start: datetime.datetime,
    window_end: datetime.datetime,
) -> list[dict[str, Any]]:
    """Pod/Event rows are filtered to the scoped pods, but Deployment
    and ReplicaSet rows are always included for the namespace -- their
    resource_name is a workload name, not a pod name, and dropping
    them would blind the recent-deploy-diff feature.

    The last known state of each workload from *before* the window is
    included too. A Kubernetes watch only emits on change, so a
    Deployment nobody touched for ten minutes has no rows inside the
    window at all, and the first row that does appear is already the
    post-rollout state. Comparing rows within the window then finds
    nothing changed: a deliberately broken rollout reported
    recent_deploy_diff=False while its own pods sat in
    ImagePullBackOff, leaving failed_deployment to score on container
    start failures alone. The baseline for a change is the state
    before the window opened, not the earliest row inside it.
    """
    with conn.cursor(row_factory=dict_row) as cursor:
        cursor.execute(
            """
            WITH in_window AS (
                SELECT id, "timestamp", resource_kind, namespace, resource_name,
                       resource_uid, event_type, reason, observed_state, resource_version
                FROM k8s_resource_events
                WHERE namespace = %(namespace)s
                  AND "timestamp" BETWEEN %(start)s AND %(end)s
                  AND (
                      resource_name = ANY(%(pods)s)
                      OR resource_kind IN ('Deployment', 'ReplicaSet')
                  )
            ),
            prior_workload_state AS (
                SELECT DISTINCT ON (resource_kind, resource_name)
                       id, "timestamp", resource_kind, namespace, resource_name,
                       resource_uid, event_type, reason, observed_state, resource_version
                FROM k8s_resource_events
                WHERE namespace = %(namespace)s
                  AND "timestamp" < %(start)s
                  AND resource_kind IN ('Deployment', 'ReplicaSet')
                ORDER BY resource_kind, resource_name, "timestamp" DESC
            )
            SELECT * FROM in_window
            UNION
            SELECT * FROM prior_workload_state
            ORDER BY "timestamp"
            """,
            {
                "namespace": namespace,
                "start": window_start,
                "end": window_end,
                "pods": list(pods),
            },
        )
        return cursor.fetchall()


def update_evidence(
    conn: psycopg.Connection,
    incident_id: uuid.UUID | str,
    evidence_summary: dict[str, Any],
    evidence_pointers: dict[str, Any],
) -> None:
    conn.execute(
        "UPDATE incidents SET evidence_summary = %s, evidence_pointers = %s, "
        "updated_at = now() WHERE incident_id = %s",
        (json.dumps(evidence_summary), json.dumps(evidence_pointers), incident_id),
    )


def schedule_enrichment(
    conn: psycopg.Connection,
    incident_id: uuid.UUID | str,
    ticks: int,
    next_enrichment_at: datetime.datetime | None,
) -> None:
    conn.execute(
        "UPDATE incidents SET enrichment_ticks = %s, next_enrichment_at = %s, "
        "updated_at = now() WHERE incident_id = %s",
        (ticks, next_enrichment_at, incident_id),
    )


def claim_due_enrichments(conn: psycopg.Connection, limit: int = 10) -> list[dict[str, Any]]:
    """Uses clock_timestamp(), not now().

    now() is transaction_timestamp() -- frozen for the life of a
    transaction. The enrichment worker polls on a long-lived
    connection, so with now() its idea of "current time" froze at the
    first poll and no tick ever came due. clock_timestamp() is
    evaluated per statement, which is what a poller actually wants.
    """
    with conn.cursor(row_factory=dict_row) as cursor:
        cursor.execute(
            """
            SELECT incident_id, detected_at, scope, enrichment_ticks
            FROM incidents
            WHERE status = 'open'
              AND next_enrichment_at IS NOT NULL
              AND next_enrichment_at <= clock_timestamp()
            ORDER BY next_enrichment_at
            LIMIT %s
            """,
            (limit,),
        )
        return cursor.fetchall()


def load_incident(conn: psycopg.Connection, incident_id: uuid.UUID | str) -> dict[str, Any] | None:
    with conn.cursor(row_factory=dict_row) as cursor:
        cursor.execute(
            "SELECT incident_id, status, detected_at, fingerprint, scope, "
            "evidence_summary, evidence_pointers, enrichment_ticks, "
            "evidence_snapshot_id, snapshot_hash "
            "FROM incidents WHERE incident_id = %s",
            (incident_id,),
        )
        return cursor.fetchone()


def record_snapshot(
    conn: psycopg.Connection,
    incident_id: uuid.UUID | str,
    snapshot_id: str,
    snapshot_hash: str,
) -> None:
    conn.execute(
        "UPDATE incidents SET evidence_snapshot_id = %s, snapshot_hash = %s, "
        "updated_at = now() WHERE incident_id = %s",
        (snapshot_id, snapshot_hash, incident_id),
    )
