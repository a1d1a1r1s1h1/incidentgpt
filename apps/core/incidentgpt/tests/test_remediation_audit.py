"""The approval path's audit trail: who approved or rejected, written with the event.

`incident_events.actor_id` exists (infra/postgres/migrations/0002_incidents.sql) and the console
passes the approver's id to `record_rejection` / `record_execution`, which hand it to
`append_event`. For a while `append_event` had no such parameter, so both raised TypeError the
moment a human approved or rejected a plan -- after Execution had already changed the cluster,
before the outcome or the audit row was written. No test reached this code, so the suite stayed
green. These tests are that missing coverage.
"""
from __future__ import annotations

import json
import uuid
from typing import Any

from incidentgpt.detector import repository as detector_repository
from incidentgpt.remediation import repository as remediation_repository

INCIDENT = uuid.UUID("11111111-2222-4333-8444-555555555555")
PLAN = {"action": "restart_pod", "target": "pod/payment-1"}
POLICY = {"allowed": True, "violations": []}


class RecordingConnection:
    """Records every statement; stands in for a psycopg connection (no database needed)."""

    def __init__(self) -> None:
        self.statements: list[tuple[str, tuple[Any, ...]]] = []

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> RecordingConnection:
        self.statements.append((" ".join(sql.split()), tuple(params)))
        return self

    def events(self) -> list[dict[str, Any]]:
        """The rows written to incident_events, by column."""
        rows = []
        for sql, params in self.statements:
            if sql.startswith("INSERT INTO incident_events"):
                incident_id, event_type, actor_type, actor_id, payload = params
                rows.append(
                    {
                        "incident_id": incident_id,
                        "event_type": event_type,
                        "actor_type": actor_type,
                        "actor_id": actor_id,
                        "payload": json.loads(payload),
                    }
                )
        return rows

    def updates(self) -> list[tuple[str, tuple[Any, ...]]]:
        return [s for s in self.statements if s[0].startswith("UPDATE incidents")]


class TestAppendEvent:
    def test_records_who_acted_when_a_person_did(self) -> None:
        conn = RecordingConnection()
        detector_repository.append_event(
            conn, INCIDENT, "approved", actor_type="human", actor_id="operator", payload={"a": 1}
        )
        assert conn.events() == [
            {
                "incident_id": INCIDENT,
                "event_type": "approved",
                "actor_type": "human",
                "actor_id": "operator",
                "payload": {"a": 1},
            }
        ]

    def test_leaves_the_actor_empty_for_the_system(self) -> None:
        conn = RecordingConnection()
        detector_repository.append_event(conn, INCIDENT, "detected", actor_type="system")
        (event,) = conn.events()
        assert event["actor_id"] is None
        assert event["payload"] == {}

    def test_writes_the_actor_column_by_name(self) -> None:
        conn = RecordingConnection()
        detector_repository.append_event(conn, INCIDENT, "x", actor_type="human", actor_id="a")
        sql, _ = conn.statements[0]
        assert "(incident_id, event_type, actor_type, actor_id, payload)" in sql

    def test_takes_the_incident_id_as_text_too(self) -> None:
        # The API layer passes ids as strings (they are cast to uuid by the database).
        conn = RecordingConnection()
        detector_repository.append_event(conn, str(INCIDENT), "x", actor_type="system")
        assert conn.events()[0]["incident_id"] == str(INCIDENT)


class TestRejection:
    def test_marks_the_incident_rejected_and_records_who_rejected_it(self) -> None:
        conn = RecordingConnection()
        remediation_repository.record_rejection(conn, INCIDENT, "operator", PLAN, POLICY)

        ((sql, params),) = conn.updates()
        assert "status = 'rejected'" in sql
        assert json.loads(params[1])["approval"] == {"decision": "rejected", "actor_id": "operator"}
        (event,) = conn.events()
        assert (event["event_type"], event["actor_type"], event["actor_id"]) == (
            "rejected",
            "human",
            "operator",
        )
        assert event["payload"] == {"plan": PLAN, "policy_decision": POLICY}


class TestExecution:
    def test_an_applied_action_is_remediated_and_attributed_to_the_approver(self) -> None:
        conn = RecordingConnection()
        outcome = {"applied": True, "action": "restart_pod"}
        remediation_repository.record_execution(conn, INCIDENT, "operator", PLAN, POLICY, outcome)

        ((_, params),) = conn.updates()
        assert params[0] == "remediated"
        stored = json.loads(params[2])
        assert stored["approval"] == {"decision": "approved", "actor_id": "operator"}
        assert stored["execution"] == outcome

        approved, attempt = conn.events()
        assert (approved["event_type"], approved["actor_type"], approved["actor_id"]) == (
            "approved",
            "human",
            "operator",
        )
        # The attempt itself is the system's record, with no person attached.
        assert (attempt["event_type"], attempt["actor_type"], attempt["actor_id"]) == (
            remediation_repository.ATTEMPT_EVENT_TYPE,
            "system",
            None,
        )
        assert attempt["payload"] == outcome

    def test_a_failed_action_is_recorded_as_failed_not_remediated(self) -> None:
        conn = RecordingConnection()
        remediation_repository.record_execution(
            conn, INCIDENT, "operator", PLAN, POLICY, {"applied": False, "error": "boom"}
        )
        ((_, params),) = conn.updates()
        assert params[0] == "remediation_failed"
        # ...and the approval is still attributed.
        assert conn.events()[0]["actor_id"] == "operator"


class TestAuthenticatedAccount:
    """The approver's name is typed into a form (the reviewers sign by name), so on its own it proves nothing.
    The account that was really signed in is recorded beside it. It is only added when there is one, so the
    records of callers that have no session look exactly as before."""

    def test_a_rejection_records_the_signed_in_account_beside_the_typed_name(self) -> None:
        conn = RecordingConnection()
        remediation_repository.record_rejection(
            conn, INCIDENT, "Adarsh Kumar", PLAN, POLICY, authenticated_as="operator"
        )

        ((_, params),) = conn.updates()
        assert json.loads(params[1])["approval"] == {
            "decision": "rejected",
            "actor_id": "Adarsh Kumar",
            "authenticated_as": "operator",
        }
        (event,) = conn.events()
        assert event["actor_id"] == "Adarsh Kumar"  # the column keeps the name the reviewers use
        assert event["payload"] == {"plan": PLAN, "policy_decision": POLICY, "authenticated_as": "operator"}

    def test_an_approval_records_it_too(self) -> None:
        conn = RecordingConnection()
        remediation_repository.record_execution(
            conn, INCIDENT, "Adarsh Kumar", PLAN, POLICY, {"applied": True}, authenticated_as="operator"
        )

        ((_, params),) = conn.updates()
        assert json.loads(params[2])["approval"] == {
            "decision": "approved",
            "actor_id": "Adarsh Kumar",
            "authenticated_as": "operator",
        }
        approved, _attempt = conn.events()
        assert approved["payload"]["authenticated_as"] == "operator"

    def test_nothing_is_added_when_there_is_no_session(self) -> None:
        conn = RecordingConnection()
        remediation_repository.record_execution(conn, INCIDENT, "sam", PLAN, POLICY, {"applied": True})

        ((_, params),) = conn.updates()
        assert "authenticated_as" not in json.loads(params[2])["approval"]
        assert "authenticated_as" not in conn.events()[0]["payload"]


class TestVerification:
    def test_a_recovered_service_is_verified(self) -> None:
        conn = RecordingConnection()
        remediation_repository.record_verification(conn, INCIDENT, {"remediation_verified": True})
        ((_, params),) = conn.updates()
        assert params[0] == "verified"
        (event,) = conn.events()
        assert (event["event_type"], event["actor_type"]) == ("verified", "system")

    def test_a_service_that_did_not_recover_is_not(self) -> None:
        conn = RecordingConnection()
        remediation_repository.record_verification(
            conn, INCIDENT, {"remediation_verified": False, "reason": "still crashing"}
        )
        ((_, params),) = conn.updates()
        assert params[0] == "verification_failed"
