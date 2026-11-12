"""A trigger about a pod whose incident is already being remediated joins that incident instead of opening one.

On 12 Nov 2026 an approved `restart_pod` deleted a payment pod that had been OOM-killed 27 minutes earlier. The
Watcher saw the old pod's last updates and reported the failure again, and Core opened a second incident for a
pod it was already fixing (`c52dc94f`, a duplicate of `a8047819`). Core's de-duplication only folded a trigger
into an incident that was `open` AND in the same minute (the minute is part of the fingerprint), so anything
later opened a new incident.

Now a trigger for the same namespace, workload and failure family as an incident whose fix has been executed
(`remediated`, waiting for verification) is recorded on that incident (`trigger_received`) and no new one is
opened. Two details matter:

* The incident is still `open` while the approval request is running, and the cluster action (the pod delete,
  which is what produces the stray trigger) happens inside that request, before it commits. So the lookup takes
  a share lock on the candidate rows and waits for an approval in flight to commit, then reads what it recorded.
  The wait is bounded; on a timeout Core carries on as it always did and opens the incident.
* Incidents that are merely `open` do NOT absorb later triggers. Evaluation trials leave their incidents open,
  and the next trial's trigger must not be swallowed by the previous trial's incident.
"""
from __future__ import annotations

import datetime
import os
import threading

import psycopg
import pytest
from incidentgpt.detector import fingerprint, repository, service
from incidentgpt.detector.schemas import NormalizedTrigger
from psycopg.conninfo import make_conninfo

UTC = datetime.timezone.utc
FIRST_KILL = datetime.datetime(2026, 11, 12, 22, 1, 44, tzinfo=UTC)

pytestmark = pytest.mark.db


def _trigger(*, minutes_later=0, namespace="demo", workload="payment-abc", family="memory_exhaustion"):
    return NormalizedTrigger(
        source="watcher",
        namespace=namespace,
        workload=workload,
        failure_family=family,
        detected_at=FIRST_KILL + datetime.timedelta(minutes=minutes_later),
        raw={},
    )


def _incident(conn, *, status, namespace="demo", workload="payment-abc", family="memory_exhaustion") -> str:
    fp = fingerprint.compute_fingerprint(namespace, workload, family, FIRST_KILL)
    incident_id = repository.create_incident(conn, fp, FIRST_KILL)
    conn.execute("UPDATE incidents SET status = %s WHERE incident_id = %s", (status, incident_id))
    conn.commit()
    return str(incident_id)


def _incident_count(conn) -> int:
    return conn.execute("SELECT count(*) FROM incidents").fetchone()[0]


def _trigger_events(conn, incident_id: str) -> int:
    return conn.execute(
        "SELECT count(*) FROM incident_events WHERE incident_id = %s AND event_type = 'trigger_received'",
        (incident_id,),
    ).fetchone()[0]


def _second_connection(scratch_db) -> psycopg.Connection:
    return psycopg.connect(make_conninfo(os.environ["INCIDENTGPT_TEST_ADMIN_URL"], dbname=scratch_db.info.dbname))


# --- what joins an incident, and what does not ------------------------------------------------------------


@pytest.mark.parametrize("minutes_later", [1, 27, 60 * 24 * 3])
def test_a_trigger_for_a_remediated_incident_joins_it_whatever_the_minute(scratch_db, minutes_later):
    existing = _incident(scratch_db, status="remediated")

    result = service.handle_trigger(scratch_db, _trigger(minutes_later=minutes_later))

    assert result == (existing, False)
    assert _incident_count(scratch_db) == 1
    assert _trigger_events(scratch_db, existing) == 1  # recorded on the incident, not lost


def test_an_open_incident_from_an_earlier_minute_does_not_absorb_a_new_trigger(scratch_db):
    # Evaluation trials leave their incidents open; the next trial's trigger has to open its own.
    _incident(scratch_db, status="open")

    incident_id, created = service.handle_trigger(scratch_db, _trigger(minutes_later=27))

    assert created is True
    assert _incident_count(scratch_db) == 2


@pytest.mark.parametrize("status", ["verified", "verification_failed", "remediation_failed", "rejected"])
def test_a_concluded_incident_does_not_absorb_a_new_trigger(scratch_db, status):
    _incident(scratch_db, status=status)

    _, created = service.handle_trigger(scratch_db, _trigger(minutes_later=27))

    assert created is True


@pytest.mark.parametrize(
    "other",
    [
        {"workload": "payment-abcd"},  # a longer name that starts like the remediated pod's
        {"family": "cpu_throttling"},  # same pod, a different failure
        {"namespace": "prod"},  # same pod name elsewhere
    ],
)
def test_a_different_pod_failure_or_namespace_opens_its_own_incident(scratch_db, other):
    _incident(scratch_db, status="remediated")

    _, created = service.handle_trigger(scratch_db, _trigger(minutes_later=27, **other))

    assert created is True
    assert _incident_count(scratch_db) == 2


# --- the approval that is still running ---------------------------------------------------------------------


def _handle_in_a_thread(conn, trigger):
    outcome: dict = {}

    def run():
        try:
            outcome["result"] = service.handle_trigger(conn, trigger)
        except Exception as exc:  # surfaced by the test, not lost in the thread
            outcome["error"] = exc

    thread = threading.Thread(target=run)
    thread.start()
    return thread, outcome


def test_a_trigger_that_arrives_during_the_approval_waits_for_it_and_then_joins_the_incident(scratch_db):
    incident_id = _incident(scratch_db, status="open")
    other = _second_connection(scratch_db)
    try:
        # The approval request is mid-flight: it has locked the incident and recorded the outcome, but has
        # not committed. This is where restart_pod deletes the pod, so this is when the stray trigger lands.
        assert repository.lock_incident(scratch_db, incident_id) is True
        scratch_db.execute("UPDATE incidents SET status = 'remediated' WHERE incident_id = %s", (incident_id,))

        thread, outcome = _handle_in_a_thread(other, _trigger(minutes_later=27))
        thread.join(timeout=0.7)
        assert thread.is_alive(), "the trigger should wait for the approval, not decide on the old status"

        scratch_db.commit()  # the approval finishes
        thread.join(timeout=10)

        assert not thread.is_alive()
        assert outcome.get("error") is None
        assert outcome["result"] == (incident_id, False)
        assert _incident_count(scratch_db) == 1
    finally:
        other.close()


def test_a_trigger_does_not_wait_for_ever_for_a_decision(scratch_db, monkeypatch):
    # The Watcher gives up on a request after a few seconds. A decision that holds the row for longer must not
    # make the trigger hang or fail: it carries on as it always did and opens the incident.
    monkeypatch.setattr(repository, "TRIGGER_LOCK_TIMEOUT_MS", 200)
    incident_id = _incident(scratch_db, status="open")
    other = _second_connection(scratch_db)
    try:
        assert repository.lock_incident(scratch_db, incident_id) is True  # a decision, still running

        _, created = service.handle_trigger(other, _trigger(minutes_later=27))

        assert created is True
        assert _incident_count(other) == 2  # and the connection is still usable afterwards
    finally:
        scratch_db.rollback()
        other.close()
