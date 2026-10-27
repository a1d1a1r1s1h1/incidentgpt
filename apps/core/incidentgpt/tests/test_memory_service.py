"""Writing cases, in the outcome's transaction, against a real Postgres (ADR-011).

The promises under test: a concluded attempt becomes a case and a pattern update in the same transaction as the
outcome; writing is idempotent; a bookkeeping failure never blocks the operator's outcome and is visible; a
retried incident is two cases but one occurrence; and a reconcile pass finds anything that slipped through, so
the count of concluding events without a case is zero.
"""
from __future__ import annotations

import datetime
import uuid

import pytest
from incidentgpt.context import enrichment
from incidentgpt.memory import repository as memory_repository
from incidentgpt.memory import service
from psycopg.types.json import Jsonb

T0 = datetime.datetime(2026, 10, 26, 20, 0, tzinfo=datetime.UTC)
SCOPE = {"namespace": "demo", "pod": "payment-abc", "deployment": "payment"}
CORRELATION = {"decision": "candidate", "top_category": "memory_exhaustion", "top_score": 0.77}
OUTCOME = {
    "approval": {"decision": "approved", "actor_id": "sam"},
    "execution": {"applied": True, "action": "restart_pod", "target": "payment"},
    "verification": {"remediation_verified": True},
}


def add_incident(conn, *, status="verified", outcome=OUTCOME):
    incident_id = uuid.uuid4()
    conn.execute(
        "INSERT INTO incidents (incident_id, status, detected_at, fingerprint, scope, evidence_summary, "
        "correlation_result, enrichment_ticks, remediation_plan, remediation_outcome) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, 4, %s, %s)",
        (
            incident_id,
            status,
            T0,
            f"demo:payment-abc:memory_exhaustion:{incident_id.int % 10000}",
            Jsonb(SCOPE),
            Jsonb({"oom_killed_count": {"value": 5, "evidence_refs": []}}),
            Jsonb(CORRELATION),
            Jsonb({"action": "restart_pod", "target": "payment"}),
            Jsonb(outcome) if outcome else None,
        ),
    )
    return incident_id


def add_event(conn, incident_id, event_type, seconds, payload=None) -> int:
    return conn.execute(
        "INSERT INTO incident_events (incident_id, event_type, occurred_at, actor_type, payload) "
        "VALUES (%s, %s, %s, 'system', %s) RETURNING event_id",
        (incident_id, event_type, T0 + datetime.timedelta(seconds=seconds), Jsonb(payload or {})),
    ).fetchone()[0]


def verified_trail(conn, incident_id):
    add_event(conn, incident_id, "detected", 0)
    add_event(conn, incident_id, "correlated", 120, {"tick": 4, "top_category": "memory_exhaustion"})
    add_event(conn, incident_id, "approved", 150)
    add_event(conn, incident_id, "remediation_executed", 151, {"applied": True, "action": "restart_pod"})
    return add_event(conn, incident_id, "verified", 190, {"remediation_verified": True})


def cases(conn, incident_id):
    return conn.execute(
        "SELECT outcome, action, diagnosed_as, time_to_resolution_s FROM incident_cases "
        "WHERE incident_id = %s ORDER BY source_event_id",
        (incident_id,),
    ).fetchall()


def pattern(conn):
    return conn.execute(
        "SELECT occurrences FROM incident_patterns WHERE namespace = 'demo' AND workload = 'payment' "
        "AND category = 'memory_exhaustion'"
    ).fetchone()


def action_row(conn, action):
    return conn.execute(
        "SELECT verified, not_verified, resolve_seconds_sum FROM incident_pattern_actions "
        "WHERE namespace = 'demo' AND workload = 'payment' AND category = 'memory_exhaustion' AND action = %s",
        (action,),
    ).fetchone()


# --- writing --------------------------------------------------------------------------------------


@pytest.mark.db
def test_conclude_verified_writes_case_and_pattern(scratch_db):
    incident_id = add_incident(scratch_db)
    verified_trail(scratch_db, incident_id)
    assert service.conclude_attempt(scratch_db, incident_id) is True
    scratch_db.commit()
    assert cases(scratch_db, incident_id) == [("verified", "restart_pod", "memory_exhaustion", 190.0)]
    assert pattern(scratch_db) == (1,)
    assert action_row(scratch_db, "restart_pod") == (1, 0, 190.0)


@pytest.mark.db
def test_conclude_twice_is_idempotent_and_counts_once(scratch_db):
    incident_id = add_incident(scratch_db)
    verified_trail(scratch_db, incident_id)
    assert service.conclude_attempt(scratch_db, incident_id) is True
    assert service.conclude_attempt(scratch_db, incident_id) is False  # already there: nothing written
    scratch_db.commit()
    assert len(cases(scratch_db, incident_id)) == 1
    assert pattern(scratch_db) == (1,)
    assert action_row(scratch_db, "restart_pod") == (1, 0, 190.0)


@pytest.mark.db
def test_second_attempt_on_same_incident_is_a_second_case_but_one_occurrence(scratch_db):
    incident_id = add_incident(scratch_db)
    add_event(scratch_db, incident_id, "detected", 0)
    add_event(scratch_db, incident_id, "correlated", 120, {"tick": 4})
    first = add_event(scratch_db, incident_id, "remediation_executed", 151, {"applied": False, "action": "restart_pod"})
    assert service.conclude_attempt(scratch_db, incident_id, first) is True
    add_event(scratch_db, incident_id, "remediation_executed", 301, {"applied": True, "action": "restart_pod"})
    second = add_event(scratch_db, incident_id, "verified", 340, {"remediation_verified": True})
    assert service.conclude_attempt(scratch_db, incident_id, second) is True
    scratch_db.commit()
    assert [row[0] for row in cases(scratch_db, incident_id)] == ["remediation_failed", "verified"]
    assert pattern(scratch_db) == (1,)  # one incident
    assert action_row(scratch_db, "restart_pod") == (1, 1, 340.0)  # two attempts: one failed, one verified


@pytest.mark.db
def test_rejected_counts_not_verified_under_action_none(scratch_db):
    incident_id = add_incident(scratch_db, status="rejected", outcome={"approval": {"decision": "rejected"}})
    add_event(scratch_db, incident_id, "detected", 0)
    add_event(scratch_db, incident_id, "correlated", 120, {"tick": 4})
    add_event(scratch_db, incident_id, "rejected", 200, {"plan": {"action": "restart_pod"}})
    assert service.conclude_attempt(scratch_db, incident_id) is True
    scratch_db.commit()
    assert cases(scratch_db, incident_id) == [("rejected", None, "memory_exhaustion", None)]
    assert action_row(scratch_db, "none") == (0, 1, 0.0)


@pytest.mark.db
def test_an_incident_with_nothing_concluded_writes_nothing(scratch_db):
    incident_id = add_incident(scratch_db, status="open", outcome=None)
    add_event(scratch_db, incident_id, "detected", 0)
    add_event(scratch_db, incident_id, "remediation_executed", 151, {"applied": True, "action": "restart_pod"})
    assert service.conclude_attempt(scratch_db, incident_id) is False
    assert cases(scratch_db, incident_id) == []


# --- a failure never blocks the outcome ------------------------------------------------------------


@pytest.mark.db
def test_write_failure_still_commits_outcome_and_records_event(scratch_db, monkeypatch):
    incident_id = add_incident(scratch_db, status="open", outcome=None)
    verified_trail(scratch_db, incident_id)

    def boom(conn, record):
        raise RuntimeError("the vector column is unhappy")

    monkeypatch.setattr(memory_repository, "insert_case", boom)
    # The operator's outcome is written first, in the caller's transaction ...
    scratch_db.execute("UPDATE incidents SET status = 'verified' WHERE incident_id = %s", (incident_id,))
    # ... and the case write that fails inside its savepoint must not take it down.
    assert service.conclude_attempt(scratch_db, incident_id) is False
    scratch_db.commit()
    status = scratch_db.execute("SELECT status FROM incidents WHERE incident_id = %s", (incident_id,)).fetchone()[0]
    assert status == "verified"
    assert cases(scratch_db, incident_id) == []
    failed = scratch_db.execute(
        "SELECT payload FROM incident_events WHERE incident_id = %s AND event_type = 'case_write_failed'",
        (incident_id,),
    ).fetchall()
    assert len(failed) == 1 and "RuntimeError" in failed[0][0]["error"]


# --- reconcile -------------------------------------------------------------------------------------


@pytest.mark.db
def test_reconcile_fills_missing_cases(scratch_db):
    one, two = add_incident(scratch_db), add_incident(scratch_db)
    verified_trail(scratch_db, one)
    verified_trail(scratch_db, two)
    scratch_db.commit()
    assert len(memory_repository.missing_concluding_events(scratch_db)) == 2
    assert service.reconcile(scratch_db) == 2
    scratch_db.commit()
    assert len(cases(scratch_db, one)) == 1 and len(cases(scratch_db, two)) == 1


@pytest.mark.db
def test_missing_count_is_zero_after_reconcile(scratch_db):
    incident_id = add_incident(scratch_db)
    verified_trail(scratch_db, incident_id)
    scratch_db.commit()
    service.reconcile(scratch_db)
    scratch_db.commit()
    assert memory_repository.missing_concluding_events(scratch_db) == []
    assert service.reconcile(scratch_db) == 0


@pytest.mark.db
def test_an_execution_that_applied_is_not_missing_a_case_until_it_is_verified(scratch_db):
    incident_id = add_incident(scratch_db, status="remediated", outcome=None)
    add_event(scratch_db, incident_id, "remediation_executed", 151, {"applied": True, "action": "restart_pod"})
    scratch_db.commit()
    assert memory_repository.missing_concluding_events(scratch_db) == []


@pytest.mark.db
def test_a_failing_event_is_not_retried_on_every_pass(scratch_db):
    incident_id = add_incident(scratch_db)
    last = verified_trail(scratch_db, incident_id)
    scratch_db.commit()
    assert [row["event_id"] for row in memory_repository.missing_concluding_events(scratch_db)] == [last]

    scratch_db.execute(
        "INSERT INTO incident_events (incident_id, event_type, actor_type, payload) "
        "VALUES (%s, 'case_write_failed', 'system', %s)",
        (incident_id, Jsonb({"error": "boom", "source_event_id": last})),
    )
    scratch_db.commit()
    assert memory_repository.missing_concluding_events(scratch_db) == []  # backed off ...
    honest = memory_repository.missing_concluding_events(scratch_db, include_backed_off=True)
    assert [row["event_id"] for row in honest] == [last]  # ... but still counted by a health check

    scratch_db.execute(
        "UPDATE incident_events SET occurred_at = now() - interval '20 minutes' "
        "WHERE event_type = 'case_write_failed'"
    )
    scratch_db.commit()
    assert [row["event_id"] for row in memory_repository.missing_concluding_events(scratch_db)] == [last]


@pytest.mark.db
def test_the_outcome_writers_write_the_case_in_the_same_transaction(scratch_db, monkeypatch):
    from incidentgpt.remediation import repository as remediation_repository

    monkeypatch.setattr(remediation_repository, "memory_service", service)  # the real one, not the stand-in
    incident_id = add_incident(scratch_db, status="remediated", outcome={"execution": OUTCOME["execution"]})
    add_event(scratch_db, incident_id, "detected", 0)
    add_event(scratch_db, incident_id, "correlated", 120, {"tick": 4})
    add_event(scratch_db, incident_id, "remediation_executed", 151, {"applied": True, "action": "restart_pod"})
    scratch_db.commit()

    remediation_repository.record_verification(scratch_db, incident_id, {"remediation_verified": True})
    scratch_db.rollback()  # the caller's transaction is abandoned: the case must go with it
    assert cases(scratch_db, incident_id) == []

    remediation_repository.record_verification(scratch_db, incident_id, {"remediation_verified": True})
    scratch_db.commit()
    assert [row[0] for row in cases(scratch_db, incident_id)] == ["verified"]


# --- the enrichment loop runs it -------------------------------------------------------------------


class _Connection:
    closed = False

    def __init__(self):
        self.commits = 0
        self.rollbacks = 0

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        pass


class _Stop(Exception):
    pass


def _loop(monkeypatch, reconcile, cycles=2):
    calls: list[str] = []
    conn = _Connection()
    remaining = {"n": cycles}

    def sleep(_seconds):
        remaining["n"] -= 1
        if remaining["n"] <= 0:
            raise _Stop

    monkeypatch.setattr(enrichment.time, "sleep", sleep)
    monkeypatch.setattr(enrichment, "process_due_enrichments", lambda clients, conn: calls.append("enrich"))
    monkeypatch.setattr(enrichment.diagnosis_settle, "settle_unanswered", lambda conn, now: calls.append("settle") or 0)
    monkeypatch.setattr(
        enrichment.memory_service, "reconcile", lambda conn: calls.append("reconcile") or reconcile()
    )
    with pytest.raises(_Stop):
        enrichment.worker_loop(clients=object(), connection_factory=lambda: conn)
    return calls, conn


def test_the_enrichment_loop_reconciles_cases_every_pass(monkeypatch):
    calls, conn = _loop(monkeypatch, lambda: 0)
    assert calls == ["enrich", "settle", "reconcile", "enrich", "settle", "reconcile"]
    assert conn.commits == 2


def test_a_failing_reconcile_does_not_stop_enrichment(monkeypatch):
    def boom():
        raise RuntimeError("reconcile blew up")

    calls, conn = _loop(monkeypatch, boom)
    assert calls == ["enrich", "settle", "reconcile", "enrich", "settle", "reconcile"]
    assert conn.rollbacks == 2
