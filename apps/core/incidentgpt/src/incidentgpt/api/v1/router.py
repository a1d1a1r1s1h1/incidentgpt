"""The read-only JSON API (/api/v1) for the React frontend's server.

Closed by default: the router itself carries the authentication
dependency, so a route added here later is protected without anyone
remembering to protect it (test_api_v1 walks every route to prove it).
Read-only by construction: there is no write route, and Phase 1 has no
path to the cluster at all -- remediation endpoints will arrive later,
behind the `approve` scope and verified human identity.

The only logic here is parameter handling and 404/503 mapping. What an
incident *is* -- active, a duplicate signal, which pipeline stage it has
reached, its plain-language verdict -- is computed by the console's own
functions (see views.py), so the HTML console and this API cannot drift.
"""
from __future__ import annotations

import datetime
import logging
import os
from collections.abc import Iterator
from typing import Annotated, Literal
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Query, Response

from incidentgpt import db, triage
from incidentgpt.api import service_auth
from incidentgpt.api.v1 import incident_metrics, infrastructure, schemas, views
from incidentgpt.detector import repository
from incidentgpt.memory import recall as memory_recall
from incidentgpt.reasoning import repository as reasoning_repository
from incidentgpt.remediation import repository as remediation_repository

logger = logging.getLogger(__name__)

API_VERSION = "v1"
# Repeated signals for one fault are collapsed after fetching, so more raw
# rows than `limit` are read; this bounds how many.
_DEDUPE_FETCH_FACTOR = 4
_MAX_FETCH = 500


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC)


def _no_store(response: Response) -> None:
    # Live operational data: never let a browser or proxy keep a copy.
    response.headers["Cache-Control"] = "no-store"


router = APIRouter(
    prefix="/api/v1",
    tags=["incidents"],
    dependencies=[Depends(service_auth.require_scope("read")), Depends(_no_store)],
    responses={
        401: {"description": "Missing or invalid service token"},
        403: {"description": "The token's scope does not allow this"},
        503: {"description": "API access, or the database, is not available"},
    },
)


def db_conn() -> Iterator[psycopg.Connection]:
    try:
        conn = db.get_connection()
    except (psycopg.OperationalError, KeyError) as error:
        logger.error("database unavailable: %s", type(error).__name__)
        raise HTTPException(status_code=503, detail="database unavailable") from error
    with conn:
        yield conn


def prometheus_client() -> infrastructure.PrometheusLike:
    """Prometheus, as the console reads it. Late import: the console builds its clients lazily."""
    from incidentgpt.api import ui

    return ui._prometheus_client()


@router.get("/status", response_model=schemas.ServiceStatus, operation_id="get_status")
def get_status() -> schemas.ServiceStatus:
    """Is the API up, and can it reach its database? For a caller's health check."""
    try:
        with db.get_connection() as conn:
            conn.execute("SELECT 1")
        database = "ok"
    except (psycopg.Error, OSError, KeyError):
        database = "unavailable"
    return schemas.ServiceStatus(
        service="incidentgpt-core",
        api_version=API_VERSION,
        time=_now(),
        database=database,  # type: ignore[arg-type]
    )


def _incident_counts(
    conn: psycopg.Connection, *, now: datetime.datetime, dedupe: bool
) -> schemas.IncidentCounts:
    """Active and past totals over the whole table, by the same rules as the items.

    A lightweight query reads every incident; it is then de-duplicated and
    split exactly as the windowed rows are, so a count and the cards it counts
    agree, and neither depends on `limit`.
    """
    rows = repository.list_incident_signals(conn)
    entries = triage.deduplicate_incidents(rows) if dedupe else rows
    active, past = triage.partition_incidents(entries, now=now)
    return schemas.IncidentCounts(active=len(active), past=len(past))


@router.get("/incidents", response_model=schemas.IncidentList, operation_id="list_incidents")
def list_incidents(
    conn: Annotated[psycopg.Connection, Depends(db_conn)],
    limit: int = Query(50, ge=1, le=200, description="Maximum incidents returned."),
    state: Literal["active", "past", "all"] = Query(
        "all", description="active = detected in the last 30 minutes and not finished."
    ),
    dedupe: bool = Query(
        True,
        description="Collapse repeated signals for one fault into one incident, as the console does.",
    ),
) -> schemas.IncidentList:
    """Incidents, newest first.

    `counts` are the true totals over every incident in the database (after
    de-duplication when `dedupe` is on), whatever the `state` filter and the
    `limit`, so a UI can show both tabs' totals. They used to cover only the
    window read for `items`, which made them change with `limit` and silently
    cap once the table outgrew that window.
    """
    fetch = min(limit * _DEDUPE_FETCH_FACTOR, _MAX_FETCH) if dedupe else limit
    rows = repository.list_incidents(conn, limit=fetch)
    entries = (
        triage.deduplicate_incidents(rows)
        if dedupe
        else [{**row, "signal_count": 1, "first_seen": row["detected_at"]} for row in rows]
    )
    now = _now()
    active, past = triage.partition_incidents(entries, now=now)
    counts = _incident_counts(conn, now=now, dedupe=dedupe)

    tagged = [
        (entry["detected_at"], views.summary_from_row(entry, state="active", aged_out=False))
        for entry in active
    ] + [
        (entry["detected_at"], views.summary_from_row(entry, state="past", aged_out=entry["aged_out"]))
        for entry in past
    ]
    tagged.sort(key=lambda pair: pair[0], reverse=True)
    items = [summary for _, summary in tagged if state == "all" or summary.state == state]

    return schemas.IncidentList(
        items=items[:limit],
        counts=counts,
        as_of=now,
        active_window_minutes=int(triage.ACTIVE_WINDOW.total_seconds() // 60),
    )


@router.get(
    "/incidents/{incident_id}", response_model=schemas.IncidentDetail, operation_id="get_incident"
)
def get_incident(
    incident_id: UUID, conn: Annotated[psycopg.Connection, Depends(db_conn)]
) -> schemas.IncidentDetail:
    """One incident: scope, ranked hypotheses, evidence with its sources, narrative, snapshot,
    (read-only) what the console planned, allowed, approved, executed and verified, and the newest
    shadow-reasoning result if the optional worker has produced one (never the diagnosis)."""
    incident = repository.get_incident(conn, str(incident_id))
    if incident is None:
        raise HTTPException(status_code=404, detail="incident not found")
    attempts = remediation_repository.count_remediation_attempts(conn, incident_id)
    shadow = reasoning_repository.latest_shadow(conn, incident_id)
    # What the incident memory recalls (ADR-011): looked up here, with the connection, never failing the page.
    seen = memory_recall.seen_before_for_incident(conn, incident)
    return views.detail_from_record(
        incident, now=_now(), recent_attempts=attempts, shadow=shadow, seen_before=seen
    )


@router.get(
    "/incidents/{incident_id}/metrics",
    response_model=schemas.IncidentMetrics,
    operation_id="get_incident_metrics",
)
def get_incident_metrics(
    incident_id: UUID,
    conn: Annotated[psycopg.Connection, Depends(db_conn)],
    prometheus: Annotated[infrastructure.PrometheusLike, Depends(prometheus_client)],
) -> schemas.IncidentMetrics:
    """The incident's own numbers (memory, CPU, throttling, replicas unavailable, restarts) over its evidence
    window, read from Prometheus. A series that cannot be read is absent and named in `unavailable`; Prometheus
    being down is a normal 200 with every series unavailable, never an invented value."""
    incident = repository.get_incident(conn, str(incident_id))
    if incident is None:
        raise HTTPException(status_code=404, detail="incident not found")
    return incident_metrics.build_incident_metrics(prometheus, incident, now=_now())


@router.get(
    "/incidents/{incident_id}/events",
    response_model=schemas.IncidentEventList,
    operation_id="list_incident_events",
)
def list_incident_events(
    incident_id: UUID,
    conn: Annotated[psycopg.Connection, Depends(db_conn)],
    after: int = Query(0, ge=0, description="Return only events with a larger event_id."),
    limit: int = Query(200, ge=1, le=500),
) -> schemas.IncidentEventList:
    """The incident's audit timeline, oldest first. Poll with `after=next_after`."""
    if not repository.incident_exists(conn, str(incident_id)):
        raise HTTPException(status_code=404, detail="incident not found")
    rows = repository.list_incident_events(conn, str(incident_id), after=after, limit=limit)
    items = [views.event_from_row(row) for row in rows]
    return schemas.IncidentEventList(
        incident_id=incident_id,
        items=items,
        next_after=items[-1].event_id if items else after,
    )


@router.get(
    "/infrastructure",
    response_model=schemas.InfrastructureHealth,
    operation_id="get_infrastructure",
)
def get_infrastructure(
    prometheus: Annotated[infrastructure.PrometheusLike, Depends(prometheus_client)],
) -> schemas.InfrastructureHealth:
    """Nodes, cluster-wide Kubernetes health, and where the application's workloads run.

    Read from Prometheus. A part that cannot be read is null and named in `unavailable`;
    Prometheus being down is a normal 200 with everything null, never invented values.
    """
    return infrastructure.build_infrastructure(
        prometheus,
        namespace=os.environ.get("DEMO_NAMESPACE", "demo"),
        cluster_name=os.environ.get("CLUSTER_NAME"),
        now=_now(),
    )


@router.get(
    "/metrics/resources",
    response_model=schemas.ResourceMetrics,
    operation_id="get_resource_metrics",
)
def get_resource_metrics(
    prometheus: Annotated[infrastructure.PrometheusLike, Depends(prometheus_client)],
    minutes: int = Query(30, ge=1, le=180, description="How far back, in minutes."),
) -> schemas.ResourceMetrics:
    """Per-node CPU and memory (percent) and network throughput over a window.

    Same rule as /infrastructure: an unreadable part is null and named, never a made-up number.
    """
    return infrastructure.build_resource_metrics(prometheus, minutes=minutes, now=_now())
