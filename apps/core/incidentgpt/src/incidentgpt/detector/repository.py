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


# How long a trigger waits for a decision (approve, reject, verify) that is holding an incident's row. The
# Watcher gives up on its request after 5 s, so this must stay below that.
TRIGGER_LOCK_TIMEOUT_MS = 3000


def find_remediated_incident(
    conn: psycopg.Connection, namespace: str, workload: str, failure_family: str
) -> uuid.UUID | None:
    """The incident for this pod and failure whose fix has been executed and awaits verification, if any.

    The fingerprint is `namespace:workload:family:minute`, so the incident is found by its prefix (an exact
    prefix match: `starts_with`, not LIKE, because `_` in a failure family is a LIKE wildcard).

    An approval is still `open` while its request runs, and the cluster action happens inside that request,
    before it commits; the pod delete of a restart is what produces the stray trigger. So the rows are read
    with a share lock: that waits for an approval in flight to commit and then reads the status it recorded.
    The wait is bounded (`LockNotAvailable` after TRIGGER_LOCK_TIMEOUT_MS; the caller carries on without it).
    """
    prefix = f"{namespace}:{workload}:{failure_family}:"
    conn.execute("SELECT set_config('lock_timeout', %s, true)", (f"{TRIGGER_LOCK_TIMEOUT_MS}ms",))
    rows = conn.execute(
        "SELECT incident_id, status FROM incidents "
        "WHERE starts_with(fingerprint, %s) AND status IN ('open', 'remediated') "
        "ORDER BY detected_at DESC FOR SHARE",
        (prefix,),
    ).fetchall()
    return next((incident_id for incident_id, status in rows if status == "remediated"), None)


def create_incident(
    conn: psycopg.Connection, fingerprint: str, detected_at: datetime.datetime
) -> uuid.UUID:
    row = conn.execute(
        "INSERT INTO incidents (status, detected_at, fingerprint) "
        "VALUES ('open', %s, %s) RETURNING incident_id",
        (detected_at, fingerprint),
    ).fetchone()
    if row is None:
        raise RuntimeError("INSERT ... RETURNING incident_id returned no row")
    return row[0]


def update_scope(
    conn: psycopg.Connection, incident_id: uuid.UUID | str, scope: dict[str, Any]
) -> None:
    conn.execute(
        "UPDATE incidents SET scope = %s, updated_at = now() WHERE incident_id = %s",
        (json.dumps(scope), incident_id),
    )


def append_event(
    conn: psycopg.Connection,
    incident_id: uuid.UUID | str,
    event_type: str,
    actor_type: str,
    payload: dict[str, Any] | None = None,
    actor_id: str | None = None,
) -> None:
    """One row of the append-only audit trail. `actor_id` names the person behind a "human" event
    (who approved or rejected a remediation); it is left empty for the system's own events."""
    conn.execute(
        "INSERT INTO incident_events (incident_id, event_type, actor_type, actor_id, payload) "
        "VALUES (%s, %s, %s, %s, %s)",
        (incident_id, event_type, actor_type, actor_id, json.dumps(payload or {})),
    )


def list_incidents(conn: psycopg.Connection, limit: int = 100) -> list[dict[str, Any]]:
    """Newest first, with just enough to render a list row."""
    with conn.cursor(row_factory=dict_row) as cursor:
        cursor.execute(
            """
            SELECT incident_id, fingerprint, status, detected_at, enrichment_ticks,
                   scope->>'deployment' AS workload,
                   correlation_result->>'top_category' AS diagnosis,
                   correlation_result->>'top_category' AS rules_category,
                   diagnosis AS ai_diagnosis,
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


def list_incident_signals(conn: psycopg.Connection) -> list[dict[str, Any]]:
    """Every incident, newest first, with only what counting them needs.

    The totals the API reports must not depend on how much of the table a
    request happens to read, so they come from here rather than from the
    windowed `list_incidents`. The columns are exactly what the de-duplication
    (`workload`, `fingerprint`, `detected_at`, `top_score`) and the active/past
    split (`status`, `detected_at`) read; the heavier JSON columns are left
    out because there is no limit on this query.
    """
    with conn.cursor(row_factory=dict_row) as cursor:
        cursor.execute(
            """
            SELECT incident_id, fingerprint, status, detected_at,
                   scope->>'deployment' AS workload,
                   correlation_result->>'top_score' AS top_score
            FROM incidents
            ORDER BY detected_at DESC
            """
        )
        return cursor.fetchall()


def list_recent_activity(
    conn: psycopg.Connection, namespace: str, limit: int = 20
) -> list[dict[str, Any]]:
    """A global feed, newest first, blending two genuinely different
    tables: incident_events (this pipeline's own audit trail) and
    k8s_resource_events (the Watcher's raw record of Deployment
    changes -- "deployment change" is not something the detection
    pipeline itself ever logs an event for, since a rollout is not by
    itself an incident).

    The deployment-change side is deduplicated by comparing each row's
    image list against the previous row for the *same* Deployment
    (LAG), not shown for every row that merely exists. A Watcher watch
    reconnecting re-observes every Deployment's current state as if it
    were new, and without this check that reconnect alone flooded this
    feed with dozens of same-second "changes" that changed nothing --
    found live, testing this function, immediately after this session's
    own Docker restart triggered exactly that reconnect.

    event_type on the incident side is filtered to the ones
    triage.ACTIVITY_LABELS actually knows how to phrase -- context_built
    and every intermediate correlated tick fire far more often per
    incident than belongs in a summary view, not a full audit log.
    """
    with conn.cursor(row_factory=dict_row) as cursor:
        cursor.execute(
            """
            (
                SELECT ie.occurred_at AS at, ie.event_type AS kind,
                       COALESCE(i.scope->>'deployment', i.fingerprint) AS workload,
                       ie.payload AS payload
                FROM incident_events ie
                JOIN incidents i ON i.incident_id = ie.incident_id
                WHERE ie.event_type IN ('detected', 'approved', 'rejected', 'remediation_executed', 'verified')
                ORDER BY ie.occurred_at DESC
                LIMIT %(limit)s
            )
            UNION ALL
            (
                SELECT "timestamp" AS at, 'deployment_change' AS kind,
                       resource_name AS workload,
                       jsonb_build_object('images', observed_state->'images') AS payload
                FROM (
                    SELECT "timestamp", resource_name, observed_state,
                           LAG(observed_state) OVER (
                               PARTITION BY resource_name ORDER BY "timestamp"
                           ) AS prev_state
                    FROM k8s_resource_events
                    WHERE namespace = %(namespace)s AND resource_kind = 'Deployment'
                ) diffed
                WHERE prev_state IS NULL
                   OR observed_state->>'images' IS DISTINCT FROM prev_state->>'images'
                ORDER BY "timestamp" DESC
                LIMIT %(limit)s
            )
            ORDER BY at DESC
            LIMIT %(limit)s
            """,
            {"limit": limit, "namespace": namespace},
        )
        return cursor.fetchall()


def get_incident(conn: psycopg.Connection, incident_id: str) -> dict[str, Any] | None:
    with conn.cursor(row_factory=dict_row) as cursor:
        cursor.execute(
            """
            SELECT incident_id, fingerprint, status, detected_at, enrichment_ticks,
                   scope, evidence_summary, correlation_result, evidence_pointers,
                   evidence_snapshot_id, snapshot_hash, diagnosis, remediation_plan,
                   remediation_outcome
            FROM incidents
            WHERE incident_id = %s
            """,
            (incident_id,),
        )
        return cursor.fetchone()


def lock_incident(conn: psycopg.Connection, incident_id: str) -> bool:
    """Holds the incident's row until the caller commits or rolls back. Returns whether the incident exists.

    Approving, rejecting and verifying each act on the incident's state AND leave something that cannot be
    undone (a change to the cluster, an immutable case). A double click sends the request twice, and without a
    lock both read "nothing decided yet" before either writes. Taking this first makes the second request wait
    for the first to commit, and then read what it recorded."""
    with conn.cursor() as cursor:
        cursor.execute("SELECT 1 FROM incidents WHERE incident_id = %s FOR UPDATE", (incident_id,))
        return cursor.fetchone() is not None


def incident_exists(conn: psycopg.Connection, incident_id: str) -> bool:
    with conn.cursor() as cursor:
        cursor.execute("SELECT 1 FROM incidents WHERE incident_id = %s", (incident_id,))
        return cursor.fetchone() is not None


def list_incident_events(
    conn: psycopg.Connection, incident_id: str, after: int = 0, limit: int = 200
) -> list[dict[str, Any]]:
    """One incident's audit timeline, oldest first.

    `after` is an event_id cursor (exclusive): event_id is a BIGSERIAL, so
    it only ever grows, which makes it a stable resume point for a client
    polling for new events.
    """
    with conn.cursor(row_factory=dict_row) as cursor:
        cursor.execute(
            """
            SELECT event_id, event_type, occurred_at, actor_type, actor_id, payload
            FROM incident_events
            WHERE incident_id = %s AND event_id > %s
            ORDER BY event_id ASC
            LIMIT %s
            """,
            (incident_id, after, limit),
        )
        return cursor.fetchall()
