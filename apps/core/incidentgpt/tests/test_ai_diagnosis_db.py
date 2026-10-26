"""The SQL behind the AI-diagnosis worker and the settle sweep, against a real Postgres (ADR-010).

The unit tests stand in for the database; these check what only Postgres can: which rows the eligibility and
unanswered queries return, that the first write of `incidents.diagnosis` wins, and that the stored plan is
rewritten only while nobody has acted on the incident.
"""
from __future__ import annotations

import datetime
import itertools
import uuid
from typing import Any

import pytest
from incidentgpt.reasoning import records, repository
from psycopg.types.json import Jsonb

pytestmark = pytest.mark.db

T0 = datetime.datetime.now(datetime.UTC)
SCOPE = {"namespace": "demo", "pod": "payment-abc", "deployment": "payment"}
CORRELATION = {"decision": "candidate", "top_category": "memory_exhaustion", "top_score": 0.77}
_counter = itertools.count(1)


def add_incident(
    conn,
    *,
    minutes_old: float = 10,
    ticks: int = 4,
    status: str = "open",
    diagnosis: dict | None = None,
    plan: dict | None = None,
    outcome: dict | None = None,
    converged_seconds_ago: float | None = None,
) -> uuid.UUID:
    incident_id = uuid.uuid4()
    conn.execute(
        "INSERT INTO incidents (incident_id, status, detected_at, fingerprint, scope, evidence_summary, "
        "correlation_result, enrichment_ticks, diagnosis, remediation_plan, remediation_outcome) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            incident_id,
            status,
            T0 - datetime.timedelta(minutes=minutes_old),
            f"demo:payment-abc:memory_exhaustion:{next(_counter)}",
            Jsonb(SCOPE),
            Jsonb({"oom_killed_count": {"value": 5, "evidence_refs": ["k8s_resource_event:1"]}}),
            Jsonb(CORRELATION),
            ticks,
            Jsonb(diagnosis) if diagnosis else None,
            Jsonb(plan) if plan else None,
            Jsonb(outcome) if outcome else None,
        ),
    )
    if converged_seconds_ago is not None:
        add_event(conn, incident_id, "correlated", {"tick": 4}, seconds_ago=converged_seconds_ago)
    conn.commit()
    return incident_id


def add_event(conn, incident_id, event_type: str, payload: dict | None = None, seconds_ago: float = 0) -> None:
    conn.execute(
        "INSERT INTO incident_events (incident_id, event_type, occurred_at, actor_type, payload) "
        "VALUES (%s, %s, %s, 'system', %s)",
        (incident_id, event_type, T0 - datetime.timedelta(seconds=seconds_ago), Jsonb(payload or {})),
    )
    conn.commit()


def stored(conn, incident_id) -> tuple[Any, Any]:
    return conn.execute(
        "SELECT diagnosis, remediation_plan FROM incidents WHERE incident_id = %s", (incident_id,)
    ).fetchone()


def ids(rows) -> set:
    return {row["incident_id"] for row in rows}


# --- eligibility -----------------------------------------------------------------------------------


def test_ai_mode_wants_incidents_without_a_diagnosis_even_if_they_were_reasoned_about_in_shadow(scratch_db):
    shadowed = add_incident(scratch_db)
    add_event(scratch_db, shadowed, "reasoning_shadow", {"mode": "shadow"})
    diagnosed = add_incident(scratch_db, diagnosis={"status": "abstained", "schema": 1})
    in_shadow_mode = ids(repository.list_eligible(scratch_db, lookback_minutes=120))
    in_ai_mode = ids(repository.list_eligible(scratch_db, lookback_minutes=120, writes_diagnosis=True))
    assert shadowed not in in_shadow_mode  # shadow mode: one result per incident, as ever
    assert in_ai_mode == {shadowed}  # ai mode: it still has no diagnosis; the one that has is skipped
    assert diagnosed not in in_ai_mode


def test_eligibility_reports_the_failures_so_far_and_stops_at_the_limit(scratch_db):
    once = add_incident(scratch_db)
    add_event(scratch_db, once, "reasoning_shadow_failed")
    twice = add_incident(scratch_db)
    add_event(scratch_db, twice, "reasoning_shadow_failed")
    add_event(scratch_db, twice, "reasoning_shadow_failed")
    rows = repository.list_eligible(scratch_db, lookback_minutes=120, writes_diagnosis=True)
    assert {row["incident_id"]: row["failures"] for row in rows} == {once: 1}


# --- unanswered ------------------------------------------------------------------------------------


def unanswered_ids(conn, now=T0, **kwargs) -> set:
    return ids(
        repository.list_unanswered(
            conn, now=now, deadline_seconds=120, lookback_minutes=120, converged_ticks=4, **kwargs
        )
    )


def test_unanswered_waits_inside_the_deadline(scratch_db):
    inside = add_incident(scratch_db, converged_seconds_ago=60)
    past = add_incident(scratch_db, converged_seconds_ago=180)
    assert unanswered_ids(scratch_db) == {past}
    assert inside not in unanswered_ids(scratch_db)


def test_unanswered_skips_incidents_that_have_a_diagnosis(scratch_db):
    add_incident(scratch_db, converged_seconds_ago=600, diagnosis={"status": "abstained", "schema": 1})
    assert unanswered_ids(scratch_db) == set()


def test_unanswered_includes_history_older_than_the_lookback_whatever_its_ticks(scratch_db):
    history = add_incident(scratch_db, minutes_old=5 * 60, ticks=2, status="verified")
    assert history in unanswered_ids(scratch_db)


def test_unanswered_ignores_a_recent_incident_that_has_not_converged(scratch_db):
    add_incident(scratch_db, minutes_old=1, ticks=1)
    assert unanswered_ids(scratch_db) == set()


def test_unanswered_falls_back_to_the_detection_time_without_a_convergence_event(scratch_db):
    # No tick-4 `correlated` event (an older row): measured from detection, so it cannot wait for ever.
    old = add_incident(scratch_db, minutes_old=30, converged_seconds_ago=None)
    assert old in unanswered_ids(scratch_db)


# --- recording -------------------------------------------------------------------------------------


def diagnosed(category: str) -> dict:
    payload = {
        "generated_at": T0.isoformat(),
        "duration_seconds": 1.0,
        "result": {
            "decision": "select_alternate",
            "selected_hypothesis": category,
            "supporting_evidence": ["k8s_resource_event:1"],
            "contradictory_evidence": [],
            "reasoning_confidence": 0.8,
            "rationale": "because",
            "grounding": {"grounded": True, "problems": []},
            "provider": {"name": "fake", "model": "fake-model"},
        },
    }
    return records.diagnosis_record(payload, rules_category="memory_exhaustion")


def test_the_first_write_wins(scratch_db):
    incident_id = add_incident(scratch_db)
    first, second = diagnosed("cpu_throttling"), diagnosed("network_latency")
    assert repository.record_ai_diagnosis(scratch_db, incident_id, first, {"action": None}) is True
    assert repository.record_ai_diagnosis(scratch_db, incident_id, second, {"action": None}) is False
    scratch_db.commit()
    diagnosis, _ = stored(scratch_db, incident_id)
    assert diagnosis["category"] == "cpu_throttling"
    events = scratch_db.execute(
        "SELECT count(*) FROM incident_events WHERE incident_id = %s AND event_type = 'diagnosed'", (incident_id,)
    ).fetchone()
    assert events[0] == 1


def test_recording_syncs_the_plan_while_nobody_has_acted(scratch_db):
    incident_id = add_incident(scratch_db, plan={"action": "restart_pod", "target": "payment"})
    plan = records.plan_for(diagnosed("cpu_throttling"), SCOPE, {})
    repository.record_ai_diagnosis(scratch_db, incident_id, diagnosed("cpu_throttling"), plan)
    scratch_db.commit()
    assert stored(scratch_db, incident_id)[1]["action"] == "scale_replicas"

    other = add_incident(scratch_db, plan={"action": "restart_pod", "target": "payment"})
    abstained = records.fallback_record("not_run", rules_category=None, now=T0)
    repository.record_ai_diagnosis(scratch_db, other, abstained, {"action": None})
    scratch_db.commit()
    assert stored(scratch_db, other)[1] is None  # no category, no plan, so not "awaiting approval"


def test_recording_leaves_an_acted_on_plan_alone(scratch_db):
    approved = {"approval": {"decision": "approved", "actor_id": "sam"}}
    incident_id = add_incident(
        scratch_db, status="remediated", plan={"action": "restart_pod", "target": "payment"}, outcome=approved
    )
    plan = records.plan_for(diagnosed("cpu_throttling"), SCOPE, {})
    assert repository.record_ai_diagnosis(scratch_db, incident_id, diagnosed("cpu_throttling"), plan) is True
    scratch_db.commit()
    diagnosis, stored_plan = stored(scratch_db, incident_id)
    assert diagnosis["category"] == "cpu_throttling"  # the diagnosis is recorded
    assert stored_plan["action"] == "restart_pod"  # the plan a person approved is not rewritten
