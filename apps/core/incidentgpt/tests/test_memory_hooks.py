"""The outcome writers hand a concluded attempt to the incident memory (ADR-011).

`record_rejection`, `record_execution` (when it did not apply) and `record_verification` are the three places
an attempt concludes. Each must call `conclude_attempt` in the same transaction; an execution that applied is
not a conclusion (its verification is), so it must not.
"""
from __future__ import annotations

import uuid
from typing import Any

from incidentgpt.remediation import repository as remediation_repository
from test_remediation_audit import POLICY, PLAN, RecordingConnection

INCIDENT = uuid.UUID("11111111-2222-4333-8444-555555555555")


def watch(monkeypatch) -> list[tuple[Any, Any]]:
    calls: list[tuple[Any, Any]] = []
    monkeypatch.setattr(
        remediation_repository.memory_service,
        "conclude_attempt",
        lambda conn, incident_id, source_event_id=None: calls.append((conn, incident_id)) or True,
    )
    return calls


def test_record_verification_calls_conclude(monkeypatch):
    calls = watch(monkeypatch)
    conn = RecordingConnection()
    remediation_repository.record_verification(conn, INCIDENT, {"remediation_verified": True})
    assert calls == [(conn, INCIDENT)]
    # The case is written after the verification's own event, so it can read it from the trail.
    assert [event["event_type"] for event in conn.events()] == ["verified"]


def test_record_rejection_calls_conclude(monkeypatch):
    calls = watch(monkeypatch)
    conn = RecordingConnection()
    remediation_repository.record_rejection(conn, INCIDENT, "sam", PLAN, POLICY)
    assert calls == [(conn, INCIDENT)]


def test_record_execution_failure_calls_conclude(monkeypatch):
    calls = watch(monkeypatch)
    conn = RecordingConnection()
    remediation_repository.record_execution(conn, INCIDENT, "sam", PLAN, POLICY, {"applied": False, "error": "x"})
    assert calls == [(conn, INCIDENT)]


def test_record_execution_success_does_not_conclude(monkeypatch):
    calls = watch(monkeypatch)
    conn = RecordingConnection()
    remediation_repository.record_execution(conn, INCIDENT, "sam", PLAN, POLICY, {"applied": True})
    assert calls == []
