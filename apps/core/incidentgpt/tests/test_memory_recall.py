"""Recall (ADR-011): "seen before" for the operator and similar cases for the AI, against a real Postgres.

The promises under test: the live line is a key lookup on the rollup and says the same as an indexed aggregate
over the cases (so the two cannot drift); the as-of rule means an incident only ever recalls what concluded
before it was detected; similar cases come back same-workload first, then confirmed, then by similarity, at
most three; and a failure to read the past is visible in the answer, never silently an empty history.
"""
from __future__ import annotations

import datetime
import uuid

import pytest
from incidentgpt import diagnosis
from incidentgpt.memory import cases, recall
from incidentgpt.memory import repository as memory_repository
from incidentgpt.rag.embeddings import HashingEmbedder

pytestmark = pytest.mark.db

T0 = datetime.datetime(2026, 10, 1, 12, 0, tzinfo=datetime.UTC)
FAR_FUTURE = datetime.datetime(2100, 1, 1, tzinfo=datetime.UTC)
EMBEDDER = HashingEmbedder()
KEY = {"namespace": "demo", "workload": "payment", "category": "memory_exhaustion"}


def day(n: float) -> datetime.datetime:
    return T0 + datetime.timedelta(days=n)


def concluded(
    conn,
    *,
    days: float,
    workload: str = "payment",
    category: str = "memory_exhaustion",
    action: str = "restart_pod",
    outcome: str = "verified",
    seconds: float = 190.0,
    confirmation: str = "unconfirmed",
    incident_id: uuid.UUID | None = None,
    summary: str | None = None,
):
    """Write one case, and its pattern, for an incident detected `days` after T0. Pass `incident_id` to add a
    later attempt on the same incident."""
    detected = day(days)
    first = incident_id is None
    if incident_id is None:
        incident_id = uuid.uuid4()
        conn.execute(
            "INSERT INTO incidents (incident_id, status, detected_at, fingerprint) VALUES (%s, 'verified', %s, %s)",
            (incident_id, detected, f"demo:{workload}-abc:memory_exhaustion:{incident_id.int % 10000}"),
        )
    concluded_at = detected + datetime.timedelta(seconds=seconds)
    event_id = conn.execute(
        "INSERT INTO incident_events (incident_id, event_type, occurred_at, actor_type) "
        "VALUES (%s, 'verified', %s, 'system') RETURNING event_id",
        (incident_id, concluded_at),
    ).fetchone()[0]
    text = summary or f"{workload}: {category} (rules); action {action}; outcome {outcome}."
    record = cases.CaseRecord(
        case_id=f"{incident_id}:{event_id}",
        incident_id=str(incident_id),
        source_event_id=event_id,
        namespace="demo",
        workload=workload,
        diagnosed_as=category,
        diagnosis_source="rules",
        model=None,
        outcome=outcome,
        action=action,
        detected_at=detected,
        concluded_at=concluded_at,
        time_to_first_diagnosis_s=120.0,
        time_to_resolution_s=seconds if outcome == "verified" else None,
        evidence_digest={"oom_killed_count": 5},
        timeline=[],
        summary=text,
        embedding=EMBEDDER.embed(text),
        embedder="hashing-v1",
    )
    assert memory_repository.insert_case(conn, record)
    memory_repository.upsert_pattern(conn, record, first_for_incident=first)
    if confirmation != "unconfirmed":
        conn.execute("UPDATE incident_cases SET confirmation = %s WHERE case_id = %s", (confirmation, record.case_id))
    conn.commit()
    return incident_id, record


# --- seen before -----------------------------------------------------------------------------------


def test_seen_before_none_without_history(scratch_db):
    assert recall.seen_before(scratch_db, **KEY) is None
    assert recall.seen_before_as_of(scratch_db, **KEY, as_of=FAR_FUTURE) is None


def test_seen_before_counts_occurrences_attempts_and_actions(scratch_db):
    concluded(scratch_db, days=0)
    concluded(scratch_db, days=1)
    retried, _ = concluded(scratch_db, days=2, outcome="remediation_failed", seconds=151)
    concluded(scratch_db, days=2, incident_id=retried, seconds=340)  # the same incident, fixed on the second try
    seen = recall.seen_before(scratch_db, **KEY)
    assert (seen.occurrences, seen.attempts) == (3, 4)  # three incidents, four attempts
    assert seen.actions == [recall.ActionStat("restart_pod", verified=3, not_verified=1)]
    assert seen.average_seconds_to_resolve == pytest.approx((190 + 190 + 340) / 3)
    assert seen.last_seen == day(2) + datetime.timedelta(seconds=340)
    assert len(seen.recent_cases) == 3 and seen.recent_cases[0].concluded_at == seen.last_seen
    assert seen.unavailable is None


def test_seen_before_as_of_excludes_later_cases(scratch_db):
    concluded(scratch_db, days=0)
    concluded(scratch_db, days=5)
    concluded(scratch_db, days=10)
    assert recall.seen_before_as_of(scratch_db, **KEY, as_of=day(7)).occurrences == 2
    assert recall.seen_before_as_of(scratch_db, **KEY, as_of=day(-1)) is None


def test_rollup_equals_aggregate_for_far_future_as_of(scratch_db):
    # The pin that keeps the O(1) live line and the indexed replay aggregate from drifting apart.
    concluded(scratch_db, days=0)
    concluded(scratch_db, days=1, action="scale_replicas", outcome="verification_failed")
    retried, _ = concluded(scratch_db, days=2, outcome="remediation_failed", seconds=151)
    concluded(scratch_db, days=2, incident_id=retried, seconds=340)
    concluded(scratch_db, days=3, workload="checkout")  # another workload: not in this key
    assert recall.seen_before(scratch_db, **KEY) == recall.seen_before_as_of(scratch_db, **KEY, as_of=FAR_FUTURE)


# --- similar cases ---------------------------------------------------------------------------------


def similar(conn, **kwargs):
    defaults = {
        "namespace": "demo",
        "workload": "payment",
        "categories": ["memory_exhaustion"],
        "as_of": FAR_FUTURE,
        "query_vector": EMBEDDER.embed("payment: memory_exhaustion (rules); action restart_pod; outcome verified."),
    }
    defaults.update(kwargs)
    return recall.similar_cases(conn, **defaults)


def test_similar_cases_orders_same_workload_then_confirmed_then_recent(scratch_db):
    text = "payment: memory_exhaustion (rules); action restart_pod; outcome verified."
    _, other_new = concluded(scratch_db, days=4, workload="checkout", summary=text)
    _, same_old = concluded(scratch_db, days=1, summary=text)
    _, same_confirmed = concluded(scratch_db, days=0, confirmation="ground_truth", summary=text)
    _, other_confirmed = concluded(scratch_db, days=2, workload="checkout", confirmation="human", summary=text)
    found = similar(scratch_db, limit=4)
    assert [item.case.case_id for item in found] == [
        same_confirmed.case_id,
        same_old.case_id,
        other_confirmed.case_id,
        other_new.case_id,
    ]
    assert [item.same_workload for item in found] == [True, True, False, False]
    assert [item.confirmation for item in found][:1] == ["ground_truth"]


def test_similar_cases_rank_by_similarity_within_a_tier(scratch_db):
    _, far = concluded(scratch_db, days=1, summary="totally different words about dns timeouts and certificates")
    _, near = concluded(scratch_db, days=0)  # older, but it is what the query describes
    found = similar(scratch_db)
    assert [item.case.case_id for item in found] == [near.case_id, far.case_id]
    assert found[0].similarity > found[1].similarity


def test_similar_cases_respects_as_of(scratch_db):
    concluded(scratch_db, days=0)
    concluded(scratch_db, days=10)
    assert len(similar(scratch_db, as_of=day(5))) == 1


def test_similar_cases_limit_is_three(scratch_db):
    for n in range(5):
        concluded(scratch_db, days=n)
    assert len(similar(scratch_db)) == recall.DEFAULT_CASE_LIMIT == 3


def test_similar_cases_only_the_requested_categories(scratch_db):
    concluded(scratch_db, days=0)
    concluded(scratch_db, days=1, category="cpu_throttling", action="scale_replicas")
    assert [item.case.diagnosed_as for item in similar(scratch_db, categories=["cpu_throttling"])] == ["cpu_throttling"]


def test_a_disputed_case_is_still_recalled_and_labelled(scratch_db):
    _, record = concluded(scratch_db, days=0)
    scratch_db.execute(
        "UPDATE incident_cases SET disputed = true, dispute_reason = 'wrong workload', reviewed = true, "
        "lesson = 'Restart cleared it.' WHERE case_id = %s",
        (record.case_id,),
    )
    scratch_db.commit()
    (found,) = similar(scratch_db)
    assert (found.disputed, found.dispute_reason, found.reviewed, found.lesson) == (
        True, "wrong workload", True, "Restart cleared it."
    )


# --- the line for one incident ---------------------------------------------------------------------


def incident_dict(**overrides):
    base = {
        "incident_id": uuid.uuid4(),
        "status": "open",
        "detected_at": day(20),
        "scope": {"namespace": "demo", "deployment": "payment"},
        "correlation_result": {"decision": "candidate", "top_category": "memory_exhaustion"},
        "diagnosis": None,
        "enrichment_ticks": 4,
    }
    base.update(overrides)
    return base


def test_an_open_incident_reads_the_rollup(scratch_db):
    concluded(scratch_db, days=0)
    concluded(scratch_db, days=1)
    assert recall.seen_before_for_incident(scratch_db, incident_dict()).occurrences == 2


def test_a_concluded_incident_sees_only_what_came_before_it(scratch_db):
    concluded(scratch_db, days=0)
    this, _ = concluded(scratch_db, days=5)
    seen = recall.seen_before_for_incident(
        scratch_db, incident_dict(incident_id=this, status="verified", detected_at=day(5))
    )
    assert seen.occurrences == 1  # itself is not "before"


def test_an_incident_the_ai_has_not_answered_yet_uses_the_rules_category(scratch_db, monkeypatch):
    monkeypatch.setenv(diagnosis.MODE_ENV, "ai")
    concluded(scratch_db, days=0)
    assert recall.seen_before_for_incident(scratch_db, incident_dict()).occurrences == 1


def test_an_ai_abstention_has_no_seen_before_line(scratch_db):
    concluded(scratch_db, days=0)
    abstained = {"schema": 1, "status": "abstained", "category": None}
    assert recall.seen_before_for_incident(scratch_db, incident_dict(diagnosis=abstained)) is None


def test_the_ais_category_decides_the_line(scratch_db):
    concluded(scratch_db, days=0, category="cpu_throttling", action="scale_replicas")
    record = {"schema": 1, "status": "diagnosed", "category": "cpu_throttling", "decision": "select_alternate"}
    seen = recall.seen_before_for_incident(scratch_db, incident_dict(diagnosis=record))
    assert seen.occurrences == 1 and seen.actions[0].action == "scale_replicas"


def test_no_scope_or_no_history_means_no_line(scratch_db):
    assert recall.seen_before_for_incident(scratch_db, incident_dict(scope=None)) is None
    assert recall.seen_before_for_incident(scratch_db, incident_dict()) is None


def test_a_failure_to_read_the_past_is_visible_not_silent():
    seen = recall.seen_before_for_incident(object(), incident_dict())
    assert seen is not None
    assert (seen.occurrences, seen.attempts, seen.recent_cases) == (0, 0, [])
    assert seen.unavailable and "AttributeError" in seen.unavailable
