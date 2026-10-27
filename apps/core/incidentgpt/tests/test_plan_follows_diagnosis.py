"""The stored remediation plan follows the effective diagnosis (ADR-010), and never overwrites a decision.

`incidents.remediation_plan` is read as "a plan exists, awaiting approval", so it must come from the same
diagnosis the page shows. In ai mode the AI's category decides it (the worker writes it); the enrichment tick
must then leave it alone. And once a person has approved, rejected or executed anything, the stored plan is
theirs: nothing here may rewrite or clear it.
"""
from __future__ import annotations

import datetime
import json
import uuid
from typing import Any

from incidentgpt import diagnosis
from incidentgpt.context import enrichment
from incidentgpt.remediation import repository as remediation_repository

INCIDENT = uuid.UUID("11111111-2222-4333-8444-555555555555")
GUARD = "remediation_outcome IS NULL AND status = 'open'"


class _Result:
    def __init__(self, rowcount: int) -> None:
        self.rowcount = rowcount


class RecordingConnection:
    """Stands in for a psycopg connection; `rowcount` is what the next UPDATE reports having changed."""

    def __init__(self, rowcount: int = 1) -> None:
        self.rowcount = rowcount
        self.statements: list[tuple[str, tuple[Any, ...]]] = []
        self.commits = 0

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> _Result:
        self.statements.append((" ".join(sql.split()), tuple(params)))
        return _Result(self.rowcount)

    def commit(self) -> None:
        self.commits += 1


# --- sync_plan_to_diagnosis ------------------------------------------------------------------------


def test_sync_plan_sets_plan_with_guard():
    conn = RecordingConnection()
    plan = {"action": "scale_replicas", "target": "payment"}
    assert remediation_repository.sync_plan_to_diagnosis(conn, INCIDENT, plan) is True
    ((sql, params),) = conn.statements
    assert sql.startswith("UPDATE incidents SET remediation_plan = %s")
    assert GUARD in sql
    assert json.loads(params[0]) == plan and params[1] == INCIDENT


def test_sync_plan_clears_when_there_is_no_action():
    conn = RecordingConnection()
    plan = {"action": None, "no_action_reason": "not in the catalogue"}
    assert remediation_repository.sync_plan_to_diagnosis(conn, INCIDENT, plan) is True
    ((sql, params),) = conn.statements
    assert "SET remediation_plan = NULL" in sql
    assert GUARD in sql
    assert params == (INCIDENT,)


def test_sync_plan_never_touches_an_incident_a_person_acted_on():
    # The guard is in the statement; a row it does not match changes nothing and is reported as such.
    conn = RecordingConnection(rowcount=0)
    assert remediation_repository.sync_plan_to_diagnosis(conn, INCIDENT, {"action": "restart_pod"}) is False
    assert remediation_repository.sync_plan_to_diagnosis(conn, INCIDENT, {"action": None}) is False


# --- the enrichment tick ---------------------------------------------------------------------------


def _tick(monkeypatch, written):
    """Run one enrichment tick against stand-ins; `written` collects every plan the tick stores."""
    summary = {"oom_killed_count": {"value": 5, "evidence_refs": ["k8s_resource_event:1"]}}
    monkeypatch.setattr(enrichment.builder, "build_context", lambda *a, **k: (None, summary, {"window": {}}))
    monkeypatch.setattr(enrichment.repository, "update_evidence", lambda *a, **k: None)
    monkeypatch.setattr(enrichment.repository, "schedule_enrichment", lambda *a, **k: None)
    monkeypatch.setattr(enrichment.detector_repository, "append_event", lambda *a, **k: None)
    monkeypatch.setattr(
        enrichment.correlation_engine,
        "correlate",
        lambda summary: {"decision": "candidate", "top_category": "memory_exhaustion", "top_score": 0.77},
    )
    monkeypatch.setattr(enrichment.correlation_repository, "update_correlation", lambda *a, **k: None)
    monkeypatch.setattr(
        enrichment.remediation_repository,
        "update_remediation_plan",
        lambda conn, incident_id, plan: written.append(plan),
    )
    conn = RecordingConnection()
    scope = {"namespace": "demo", "pod": "payment-abc", "deployment": "payment"}
    enrichment.run_enrichment_tick(
        None, conn, INCIDENT, datetime.datetime(2026, 10, 26, 20, 0, tzinfo=datetime.UTC), scope, 0
    )
    return conn


def test_enrichment_tick_writes_rules_plan_in_rules_mode(monkeypatch):
    written: list[dict] = []
    conn = _tick(monkeypatch, written)
    assert [plan["action"] for plan in written] == ["restart_pod"]
    assert conn.commits == 1


def test_enrichment_tick_skips_plan_in_ai_mode(monkeypatch):
    monkeypatch.setenv(diagnosis.MODE_ENV, "ai")
    written: list[dict] = []
    conn = _tick(monkeypatch, written)
    assert written == []  # the AI's category decides the plan, and the worker writes it
    assert conn.commits == 1  # the tick itself still completes
