"""Writing a case when an attempt concludes, and reconciling any that were missed (ADR-011).

`conclude_attempt` runs inside the transaction of the outcome that caused it (an approval that failed or was
verified, or a rejection), as a savepoint. If writing the case fails, the savepoint is rolled back and the
operator's outcome still commits: a bookkeeping fault must not stop anyone recording what they did. The failure
is not silent either: a `case_write_failed` event is appended, and `reconcile` writes the case on a later pass.
Because a case is keyed by its concluding event, writing it again is a no-op.

There is no switch. Nothing here can be turned off by a setting, because a switch is a way to leave an incident
out.
"""
from __future__ import annotations

import logging
from typing import Any

import psycopg

from incidentgpt.detector import repository as detector_repository
from incidentgpt.memory import cases, repository
from incidentgpt.rag.embeddings import HashingEmbedder

logger = logging.getLogger(__name__)

CASE_WRITE_FAILED = repository.CASE_WRITE_FAILED_EVENT
# Every event of an incident is read to build its case; an incident has a handful, so this is a ceiling.
MAX_EVENTS = 1000

_EMBEDDER = HashingEmbedder()


def _write(conn: psycopg.Connection, incident_id: Any, source_event_id: int | None) -> bool:
    incident = detector_repository.get_incident(conn, str(incident_id))
    if incident is None:
        return False
    events = detector_repository.list_incident_events(conn, str(incident_id), after=0, limit=MAX_EVENTS)
    concluding = cases.concluding_events(events)
    if source_event_id is None:
        # The caller has just appended the concluding event, so it is the newest one.
        source = concluding[-1] if concluding else None
    else:
        source = next((e for e in concluding if int(e["event_id"]) == int(source_event_id)), None)
    if source is None:
        return False
    record = cases.build_case(incident, events, source, embedder=_EMBEDDER)
    if not repository.insert_case(conn, record):
        return False
    repository.upsert_pattern(
        conn,
        record,
        first_for_incident=repository.first_case_for_incident(conn, record.incident_id, record.case_id),
    )
    return True


def _record_failure(conn: psycopg.Connection, incident_id: Any, source_event_id: int | None, error: Exception) -> None:
    try:
        detector_repository.append_event(
            conn,
            incident_id,
            CASE_WRITE_FAILED,
            actor_type="system",
            payload={
                "error": cases.sanitize_text(f"{type(error).__name__}: {error}", limit=300),
                "source_event_id": source_event_id,
            },
        )
    except Exception:  # even recording the failure must not block the outcome
        logger.exception("could not record case_write_failed for incident %s", incident_id)


def conclude_attempt(conn: psycopg.Connection, incident_id: Any, source_event_id: int | None = None) -> bool:
    """Write the case for the newest concluding event (or the one named). Never raises.

    Returns whether a case was written: False if there was nothing to write, it already existed, or the write
    failed (in which case a `case_write_failed` event says so and `reconcile` will retry).
    """
    try:
        with conn.transaction():  # a savepoint inside the caller's transaction
            return _write(conn, incident_id, source_event_id)
    except Exception as error:
        logger.exception("writing the case for incident %s failed", incident_id)
        _record_failure(conn, incident_id, source_event_id, error)
        return False


def reconcile(conn: psycopg.Connection, limit: int = 200) -> int:
    """Write every missing case. Returns how many were written."""
    written = 0
    for row in repository.missing_concluding_events(conn, limit):
        if conclude_attempt(conn, row["incident_id"], row["event_id"]):
            written += 1
    return written
