"""Incremental enrichment worker.

A single background thread polls for incidents whose next tick is due,
rather than spawning a timer per incident: tick state lives in the
`incidents` row, so ticks survive a Core restart and exactly one place
decides what is due.

Tick accounting: the initial build at detection counts as tick 1, and
the remaining ticks fire at detected_at + 30s/60s/120s per the design
spec's incremental context building.
"""
from __future__ import annotations

import datetime
import logging
import time
from typing import Any, Callable

import psycopg

from incidentgpt import diagnosis, diagnosis_settle
from incidentgpt.context import builder, repository
from incidentgpt.context.builder import ContextClients
from incidentgpt.correlation import engine as correlation_engine
from incidentgpt.correlation import repository as correlation_repository
from incidentgpt.detector import repository as detector_repository
from incidentgpt.memory import service as memory_service
from incidentgpt.remediation import planner as remediation_planner
from incidentgpt.remediation import repository as remediation_repository

logger = logging.getLogger(__name__)

ENRICHMENT_OFFSETS_SECONDS = (30, 60, 120)
POLL_INTERVAL_SECONDS = 5


def next_enrichment_time(
    detected_at: datetime.datetime, completed_ticks: int
) -> datetime.datetime | None:
    """None once every scheduled tick has run -- that's what stops the
    worker picking the incident up again."""
    index = completed_ticks - 1
    if index < 0 or index >= len(ENRICHMENT_OFFSETS_SECONDS):
        return None
    return detected_at + datetime.timedelta(seconds=ENRICHMENT_OFFSETS_SECONDS[index])


def run_enrichment_tick(
    clients: ContextClients,
    conn: psycopg.Connection,
    incident_id: Any,
    detected_at: datetime.datetime,
    scope: dict[str, Any] | None,
    completed_ticks: int,
) -> dict[str, Any]:
    """Rebuilds context over a window extended to now, stores the
    refreshed evidence summary, and re-runs correlation against it.

    Correlation re-runs on every tick rather than once at detection:
    new evidence can reorder the hypotheses, and a weak early lead
    should be able to lose to something that only becomes visible
    later."""
    _raw, summary, pointers = builder.build_context(clients, conn, scope or {}, detected_at)
    repository.update_evidence(conn, incident_id, summary, pointers)

    ticks = completed_ticks + 1
    repository.schedule_enrichment(conn, incident_id, ticks, next_enrichment_time(detected_at, ticks))
    detector_repository.append_event(
        conn,
        incident_id,
        "context_built",
        actor_type="system",
        payload={"tick": ticks, "window": pointers.get("window")},
    )

    correlation_result = correlation_engine.correlate(summary)
    correlation_repository.update_correlation(conn, incident_id, correlation_result)
    detector_repository.append_event(
        conn,
        incident_id,
        "correlated",
        actor_type="system",
        payload={
            "tick": ticks,
            "decision": correlation_result["decision"],
            "top_category": correlation_result["top_category"],
            "top_score": correlation_result["top_score"],
        },
    )

    # A recommendation only -- nothing here executes or auto-approves
    # anything. Recomputed every tick against the freshest evidence for
    # the same reason correlation is: a plan proposed at tick 1 can
    # become wrong by tick 3, and this is a live read for a human to
    # act on, not a decision being made on their behalf.
    #
    # Only written when there is an actual action: pipeline_stage()
    # reads this column's mere presence as "a plan exists, awaiting
    # approval", so persisting a no-action plan (abstained, or a
    # category the catalog has nothing for) would misreport an
    # incident as awaiting approval when there is nothing to approve.
    # The Policy Engine's verdict is deliberately not computed or
    # stored here -- it is cheap and pure, and is recomputed fresh
    # wherever it is shown or acted on, against live cluster state
    # rather than a snapshot that could go stale between ticks.
    #
    # In ai mode the plan comes from the AI's diagnosis, which the worker writes once it has decided
    # (ADR-010): storing the rules' plan here would show an incident as awaiting approval for a cause the
    # AI may be about to overrule.
    if diagnosis.diagnosis_mode() == "rules":
        plan = remediation_planner.plan_remediation(
            correlation_result.get("top_category"), scope or {}, summary
        )
        if plan.get("action"):
            remediation_repository.update_remediation_plan(conn, incident_id, plan)

    conn.commit()
    return summary


def process_due_enrichments(clients: ContextClients, conn: psycopg.Connection) -> int:
    due = repository.claim_due_enrichments(conn)
    for incident in due:
        try:
            run_enrichment_tick(
                clients,
                conn,
                incident["incident_id"],
                incident["detected_at"],
                incident["scope"],
                incident["enrichment_ticks"],
            )
        except Exception:
            logger.exception("enrichment tick failed for incident %s", incident["incident_id"])
            conn.rollback()
    return len(due)


def worker_loop(
    clients: ContextClients,
    connection_factory: Callable[[], psycopg.Connection],
    poll_interval_seconds: int = POLL_INTERVAL_SECONDS,
) -> None:
    logger.info("enrichment worker started")
    conn: psycopg.Connection | None = None

    while True:
        try:
            # Connecting happens inside the loop, not before it. Both
            # `connection_factory()` calls used to sit outside any
            # handler -- the initial one, and the one in this loop's own
            # recovery path -- so a connection failure escaped and killed
            # the thread outright. That is exactly what happened on a
            # cluster restart: Postgres's DNS name was briefly
            # unresolvable while Core was starting, the worker died, and
            # nothing restarted it. Every incident for the life of that
            # pod then got its initial context build and no enrichment
            # ticks at all -- silently, because the incidents still
            # looked well-formed. There must be no path out of this loop.
            if conn is None or conn.closed:
                conn = connection_factory()

            process_due_enrichments(clients, conn)
            # In ai mode, settle incidents the AI never answered to the rules (ADR-010). Its own handler:
            # a failure here must not cost the enrichment ticks above, nor kill the worker.
            try:
                diagnosis_settle.settle_unanswered(conn, now=datetime.datetime.now(datetime.UTC))
            except Exception:
                logger.exception("settling unanswered diagnoses failed")
                conn.rollback()
            # Write any case that was missed (ADR-011): the outcome writers do it in their own transaction,
            # this catches whatever slipped through. Its own handler for the same reason as above.
            try:
                memory_service.reconcile(conn)
            except Exception:
                logger.exception("reconciling incident cases failed")
                conn.rollback()
            # End the transaction each cycle so the connection doesn't
            # sit idle-in-transaction between polls (which pins a
            # snapshot and holds back vacuum).
            conn.commit()
        except Exception:
            logger.exception("enrichment poll failed, will reconnect")
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
                conn = None
        time.sleep(poll_interval_seconds)
