"""A decision is recorded once: approve, reject and verify refuse a second request for the same incident.

Training trial 5 was verified with a double click and recorded two `verified` events 409 ms apart, so the
incident has two permanent cases. The page stops offering the buttons once there is a decision, but the routes
did not check, and they read the incident before anyone had written to it. Approve is the worse case: a second
request would run the action on the cluster again (a second restart kills a second pod).

The routes now take a row lock on the incident first (`lock_incident`), so the second of two simultaneous
requests waits for the first to commit, then reads what it recorded and is refused with a 409.
"""
from __future__ import annotations

import datetime
import os

import psycopg
import pytest
from fastapi import HTTPException
from incidentgpt.api import ui
from incidentgpt.detector import repository
from incidentgpt.remediation import repository as remediation_repository
from psycopg.conninfo import make_conninfo
from test_ui_ai_mode import _ai_incident, _patch_console
from test_verification_window import _executed, _patch_verify

UTC = datetime.timezone.utc


class _Run:
    """The incident as it is stored, the cluster actions taken, and the order things were asked in."""

    def __init__(self, monkeypatch, outcome=None):
        self.incident = _ai_incident(remediation_outcome=outcome)
        self.applied: list[str] = []
        self.rejected: list[str] = []
        self.verified: list[str] = []
        self.authenticated: list[str | None] = []  # the signed-in account each decision was recorded with
        self.order: list[str] = []
        _patch_console(monkeypatch, None)
        monkeypatch.setattr(repository, "get_incident", self._read)
        monkeypatch.setattr(repository, "lock_incident", self._lock)
        monkeypatch.setattr(ui, "apps_v1", lambda: None)
        monkeypatch.setattr(ui, "core_v1", lambda: None)
        monkeypatch.setattr(ui, "_prometheus_client", lambda: None)
        monkeypatch.setattr(ui.triage, "active_alerts", lambda *a, **k: [])
        monkeypatch.setattr(ui.remediation_execution, "apply_action", self._apply)
        monkeypatch.setattr(remediation_repository, "record_execution", self._record_execution)
        monkeypatch.setattr(remediation_repository, "record_rejection", self._record_rejection)

    def _lock(self, conn, incident_id):
        self.order.append("lock")
        return True

    def _read(self, conn, incident_id):
        self.order.append("read")
        return self.incident

    def _store(self, **outcome):
        self.incident = {**self.incident, "remediation_outcome": {**(self.incident["remediation_outcome"] or {}), **outcome}}

    def _apply(self, apps, core, namespace, plan):
        self.applied.append(plan["action"])
        return {"applied": True, "executed_at": datetime.datetime.now(UTC).isoformat(), "action": plan["action"]}

    def _record_execution(self, conn, incident_id, actor, plan, policy, outcome, authenticated_as=None):
        self.authenticated.append(authenticated_as)
        self._store(approval={"decision": "approved", "actor_id": actor}, execution=outcome)

    def _record_rejection(self, conn, incident_id, actor, plan, policy, authenticated_as=None):
        self.authenticated.append(authenticated_as)
        self.rejected.append(actor)
        self._store(approval={"decision": "rejected", "actor_id": actor})

    def watch_verification(self, monkeypatch):
        _patch_verify(monkeypatch, [])

        def record(conn, incident_id, verification):
            self.verified.append("recorded")
            self._store(verification=verification)

        monkeypatch.setattr(remediation_repository, "record_verification", record)


def _refused(call, *args, **kwargs) -> HTTPException:
    with pytest.raises(HTTPException) as refused:
        call(*args, **kwargs)
    return refused.value


def test_a_second_approve_is_refused_and_the_cluster_is_not_touched_again(monkeypatch):
    run = _Run(monkeypatch)

    ui.approve_remediation("abc-123", actor="ops")
    second = _refused(ui.approve_remediation, "abc-123", actor="ops")

    assert second.status_code == 409
    assert "already approved by ops" in second.detail
    assert run.applied == ["scale_replicas"]  # one action on the cluster, not two


def test_a_second_reject_is_refused_and_records_nothing_more(monkeypatch):
    run = _Run(monkeypatch)

    ui.reject_remediation("abc-123", actor="ops")
    second = _refused(ui.reject_remediation, "abc-123", actor="ops")

    assert second.status_code == 409
    assert "already rejected by ops" in second.detail
    assert run.rejected == ["ops"]


def test_a_rejected_incident_cannot_then_be_approved(monkeypatch):
    run = _Run(monkeypatch)

    ui.reject_remediation("abc-123", actor="ops")
    refused = _refused(ui.approve_remediation, "abc-123", actor="ops")

    assert refused.status_code == 409
    assert run.applied == []


def test_an_approved_incident_cannot_then_be_rejected(monkeypatch):
    run = _Run(monkeypatch)

    ui.approve_remediation("abc-123", actor="ops")
    refused = _refused(ui.reject_remediation, "abc-123", actor="ops")

    assert refused.status_code == 409
    assert run.rejected == []


def test_an_approval_whose_execution_failed_is_still_a_decision(monkeypatch):
    # The page offers no second Approve after a failed execution either: the attempt is concluded.
    run = _Run(
        monkeypatch,
        outcome={"approval": {"decision": "approved", "actor_id": "ops"}, "execution": {"applied": False, "error": "x"}},
    )

    refused = _refused(ui.approve_remediation, "abc-123", actor="ops")

    assert refused.status_code == 409
    assert run.applied == []


def test_a_second_verify_is_refused_and_records_no_second_verdict(monkeypatch):
    run = _Run(monkeypatch, outcome=_executed(seconds_ago=400))
    run.watch_verification(monkeypatch)

    ui.verify_remediation_route("abc-123")
    second = _refused(ui.verify_remediation_route, "abc-123")

    assert second.status_code == 409
    assert "already verified" in second.detail
    assert run.verified == ["recorded"]  # one verdict, so one case


def test_verify_still_says_nothing_was_executed_before_it_says_anything_else(monkeypatch):
    run = _Run(monkeypatch, outcome={"approval": {"decision": "rejected", "actor_id": "ops"}})
    run.watch_verification(monkeypatch)

    refused = _refused(ui.verify_remediation_route, "abc-123")

    assert refused.status_code == 409
    assert "nothing has been successfully executed" in refused.detail


@pytest.mark.parametrize(
    "route,outcome",
    [
        (ui.approve_remediation, None),
        (ui.reject_remediation, None),
        (ui.verify_remediation_route, _executed(seconds_ago=400)),
    ],
)
def test_each_route_takes_the_lock_before_it_reads_the_incident(monkeypatch, route, outcome):
    run = _Run(monkeypatch, outcome=outcome)
    run.watch_verification(monkeypatch)
    kwargs = {} if route is ui.verify_remediation_route else {"actor": "ops"}

    route("abc-123", **kwargs)

    # Reading first would let two requests both see "nothing decided" and both go on to act.
    assert run.order[:2] == ["lock", "read"]


@pytest.mark.parametrize("route", [ui.approve_remediation, ui.reject_remediation])
def test_a_decision_is_recorded_with_the_account_that_was_signed_in(monkeypatch, route):
    # The approver's name is typed into the form; the account that really signed in is recorded beside it
    # (Task 24), so the audit trail does not rest on a text field alone.
    run = _Run(monkeypatch)
    monkeypatch.setattr(ui.auth, "current_operator", lambda: "operator")

    route("abc-123", actor="Adarsh Kumar")

    assert run.authenticated == ["operator"]


@pytest.mark.parametrize("route", [ui.approve_remediation, ui.reject_remediation])
def test_a_decision_made_with_no_session_records_no_account(monkeypatch, route):
    run = _Run(monkeypatch)

    route("abc-123", actor="Adarsh Kumar")

    assert run.authenticated == [None]


# --- what must never reach the cluster (the security review, Task 24) ---------------------------------------------
#
# Approve is the one route that changes cluster state. These pin, at the route, what the policy tests pin in the
# engine: a plan the policy denies, or no plan at all, is refused and nothing is applied or recorded.


def test_a_plan_the_policy_denies_never_reaches_the_cluster(monkeypatch):
    run = _Run(monkeypatch)
    denied = {"allowed": False, "violations": ["target namespace 'prod' is not allowed"]}
    monkeypatch.setattr(ui, "_plan_and_policy", lambda conn, incident: ({"action": "restart_pod", "target": "payment"}, denied, 0))

    refused = _refused(ui.approve_remediation, "abc-123", actor="ops")

    assert refused.status_code == 403
    assert "target namespace 'prod' is not allowed" in refused.detail
    assert run.applied == []  # the executor was never called
    assert run.incident["remediation_outcome"] is None  # and no approval was recorded


def test_an_incident_with_no_actionable_plan_cannot_be_approved(monkeypatch):
    run = _Run(monkeypatch)
    monkeypatch.setattr(ui, "_plan_and_policy", lambda conn, incident: ({"action": None}, {"allowed": True, "violations": []}, 0))

    refused = _refused(ui.approve_remediation, "abc-123", actor="ops")

    assert refused.status_code == 409
    assert run.applied == []


def test_verification_reads_where_each_pod_ended_up_and_starts_at_the_fix(monkeypatch):
    run = _Run(monkeypatch, outcome=_executed(seconds_ago=400))
    run.watch_verification(monkeypatch)
    seen: dict = {}

    def build_context(*args, **kwargs):
        seen.update(kwargs)
        return None, {}, None

    monkeypatch.setattr(ui.context_builder, "build_context", build_context)

    ui.verify_remediation_route("abc-123")

    assert seen["end_of_window"] is True  # a replica's startup burst must not fail the check
    assert seen["lookback"] == datetime.timedelta(0)  # and nothing from before the fix counts


# --- the lock itself, on a real database ----------------------------------------------------------


@pytest.mark.db
def test_lock_incident_says_whether_the_incident_exists(scratch_db):
    scratch_db.execute(
        "INSERT INTO incidents (incident_id, status, detected_at, fingerprint) VALUES (%s, 'open', now(), 'demo:x:y:1')",
        ("11111111-1111-1111-1111-111111111111",),
    )
    scratch_db.commit()

    assert repository.lock_incident(scratch_db, "11111111-1111-1111-1111-111111111111") is True
    assert repository.lock_incident(scratch_db, "22222222-2222-2222-2222-222222222222") is False


@pytest.mark.db
def test_a_second_connection_cannot_take_the_lock_until_the_first_commits(scratch_db):
    incident_id = "33333333-3333-3333-3333-333333333333"
    scratch_db.execute(
        "INSERT INTO incidents (incident_id, status, detected_at, fingerprint) VALUES (%s, 'open', now(), 'demo:x:y:2')",
        (incident_id,),
    )
    scratch_db.commit()
    other = psycopg.connect(
        make_conninfo(os.environ["INCIDENTGPT_TEST_ADMIN_URL"], dbname=scratch_db.info.dbname)
    )
    try:
        other.execute("SET lock_timeout = '300ms'")
        assert repository.lock_incident(scratch_db, incident_id) is True  # the first request, mid-flight

        with pytest.raises(psycopg.errors.LockNotAvailable):  # the second has to wait for it
            repository.lock_incident(other, incident_id)
        other.rollback()

        scratch_db.commit()  # the first request finishes
        assert repository.lock_incident(other, incident_id) is True
    finally:
        other.close()
