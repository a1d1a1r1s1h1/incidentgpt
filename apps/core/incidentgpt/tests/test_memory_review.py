"""Reviewing a case (ADR-011): the only way a case ever changes, and always with a name on it.

A case's facts never change. A person can confirm what the diagnosis really was, mark a case reviewed, write a
lesson, or dispute it. Each of those changes only the review columns and appends an `incident_events` row saying
who did it. A disputed case is not removed: it stays visible and counted, labelled. A lesson reaches the AI only
once a person has reviewed it.
"""
from __future__ import annotations

import pytest
from incidentgpt.memory import recall, review
from incidentgpt.reasoning import prompt
from test_memory_recall import FAR_FUTURE, KEY, concluded, similar

pytestmark = pytest.mark.db


def stored(conn, case_id):
    return conn.execute(
        "SELECT confirmed_as, confirmation, reviewed, lesson, disputed, dispute_reason, outcome, action "
        "FROM incident_cases WHERE case_id = %s",
        (case_id,),
    ).fetchone()


def events(conn, incident_id, event_type):
    return conn.execute(
        "SELECT actor_type, actor_id, payload FROM incident_events WHERE incident_id = %s AND event_type = %s",
        (incident_id, event_type),
    ).fetchall()


def test_confirm_updates_review_columns_and_appends_event(scratch_db):
    incident_id, record = concluded(scratch_db, days=0)
    review.confirm(scratch_db, record.case_id, "memory_exhaustion", actor="sam")
    scratch_db.commit()
    assert stored(scratch_db, record.case_id)[:2] == ("memory_exhaustion", "human")
    ((actor_type, actor_id, payload),) = events(scratch_db, incident_id, "case_confirmed")
    assert (actor_type, actor_id) == ("human", "sam")
    assert payload["case_id"] == record.case_id and payload["confirmed_as"] == "memory_exhaustion"


def test_ground_truth_is_a_distinct_provenance(scratch_db):
    _, record = concluded(scratch_db, days=0)
    review.confirm(scratch_db, record.case_id, "memory_exhaustion", actor="rehearsal", confirmation="ground_truth")
    scratch_db.commit()
    assert stored(scratch_db, record.case_id)[1] == "ground_truth"


def test_mark_reviewed_and_set_lesson_append_events_too(scratch_db):
    incident_id, record = concluded(scratch_db, days=0)
    review.set_lesson(scratch_db, record.case_id, "A restart cleared it; the leak is still there.", actor="sam")
    review.mark_reviewed(scratch_db, record.case_id, actor="sam")
    scratch_db.commit()
    assert stored(scratch_db, record.case_id)[2:4] == (True, "A restart cleared it; the leak is still there.")
    assert len(events(scratch_db, incident_id, "case_lesson")) == 1
    assert len(events(scratch_db, incident_id, "case_reviewed")) == 1


def test_dispute_keeps_case_visible_and_counted(scratch_db):
    _, record = concluded(scratch_db, days=0)
    review.dispute(scratch_db, record.case_id, "recorded against the wrong workload", actor="sam")
    scratch_db.commit()
    assert recall.seen_before(scratch_db, **KEY).occurrences == 1  # still counted
    (found,) = similar(scratch_db)
    assert found.disputed is True and found.dispute_reason == "recorded against the wrong workload"
    assert "DISPUTED" in prompt.format_case_context(None, [found])  # still shown to the AI, labelled


def test_lesson_not_offered_until_reviewed(scratch_db):
    _, record = concluded(scratch_db, days=0)
    review.set_lesson(scratch_db, record.case_id, "Raise the limit instead.", actor="sam")
    scratch_db.commit()
    (found,) = similar(scratch_db)
    assert found.lesson == "Raise the limit instead." and found.reviewed is False
    assert "Raise the limit instead." not in prompt.format_case_context(None, [found])
    review.mark_reviewed(scratch_db, record.case_id, actor="sam")
    scratch_db.commit()
    (found,) = similar(scratch_db)
    assert "Raise the limit instead." in prompt.format_case_context(None, [found])


@pytest.mark.parametrize("actor", ["", "   ", None])
def test_review_requires_actor(scratch_db, actor):
    incident_id, record = concluded(scratch_db, days=0)
    with pytest.raises(ValueError, match="actor"):
        review.confirm(scratch_db, record.case_id, "memory_exhaustion", actor=actor)
    scratch_db.rollback()
    assert stored(scratch_db, record.case_id)[:2] == (None, "unconfirmed")
    assert events(scratch_db, incident_id, "case_confirmed") == []


def test_review_cannot_change_fact_columns(scratch_db):
    _, record = concluded(scratch_db, days=0)
    review.confirm(scratch_db, record.case_id, "cpu_throttling", actor="sam")
    review.dispute(scratch_db, record.case_id, "disagree", actor="sam")
    scratch_db.commit()
    # Whatever a reviewer says, what happened is what happened.
    assert stored(scratch_db, record.case_id)[6:] == ("verified", "restart_pod")


def test_an_unknown_confirmation_or_case_or_empty_reason_is_refused(scratch_db):
    _, record = concluded(scratch_db, days=0)
    with pytest.raises(ValueError, match="confirmation"):
        review.confirm(scratch_db, record.case_id, "memory_exhaustion", actor="sam", confirmation="maybe")
    with pytest.raises(ValueError, match="category"):
        review.confirm(scratch_db, record.case_id, "  ", actor="sam")
    with pytest.raises(ValueError, match="reason"):
        review.dispute(scratch_db, record.case_id, "  ", actor="sam")
    with pytest.raises(LookupError):
        review.confirm(scratch_db, "no-such-case", "memory_exhaustion", actor="sam")
    scratch_db.rollback()


def test_the_far_future_still_sees_a_reviewed_case(scratch_db):
    _, record = concluded(scratch_db, days=0)
    review.mark_reviewed(scratch_db, record.case_id, actor="sam")
    scratch_db.commit()
    assert recall.seen_before_as_of(scratch_db, **KEY, as_of=FAR_FUTURE).occurrences == 1
