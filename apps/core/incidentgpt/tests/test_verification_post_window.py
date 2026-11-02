"""Verification measures recovery from the fix onward, never from before it.

`verify_remediation_route` rebuilt the "after the fix" evidence with `build_context(..., executed_at)`, whose
window starts a lookback (10 minutes) BEFORE the time it is given. Any OOM kill in the 10 minutes before the
fix therefore stayed inside the "after" window for good, because the window is anchored to the fix and not to
now, and a normal run (inject, wait for the AI, approve) always has the injection's own OOM kills that close.
Verification could not pass. The 29 Oct demonstration incident was refused a second time, 538 s after the
restart, for exactly this reason: OOM kills at 22:59 were counted for a fix made at 23:06.
"""
from __future__ import annotations

import datetime
import json
from typing import Any

import pytest
from incidentgpt.api import ui
from incidentgpt.context import builder
from incidentgpt.correlation.rules import feature_value
from incidentgpt.remediation import repository as remediation_repository
from incidentgpt.verification import engine as verification_engine
from incidentgpt.verification import window
from test_ui_ai_mode import _ai_incident, _patch_console

UTC = datetime.timezone.utc
EXECUTED = datetime.datetime(2026, 10, 29, 23, 6, 7, tzinfo=UTC)
NOW = EXECUTED + datetime.timedelta(minutes=5)
SCOPE = {"namespace": "demo", "pod": "payment-old", "deployment": "payment"}


class _Prometheus:
    def query_range(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return {"status": "success", "data": {"resultType": "matrix", "result": []}}


class _Loki:
    def query_range(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return {"status": "success", "data": {"result": []}}


class _Tempo:
    def search_trace_ids(self, *args: Any, **kwargs: Any) -> list[str]:
        return []

    def get_trace(self, trace_id: str) -> dict[str, Any]:
        return {}


CLIENTS = builder.ContextClients(prometheus=_Prometheus(), loki=_Loki(), tempo=_Tempo(), k8s_core=None)  # type: ignore[arg-type]


def _oom(conn, pod: str, at: datetime.datetime) -> None:
    conn.execute(
        """
        INSERT INTO k8s_resource_events
            ("timestamp", resource_kind, namespace, resource_name, resource_uid, event_type, reason, observed_state)
        VALUES (%s, 'Pod', 'demo', %s, %s, 'MODIFIED', 'OOMKilled', %s)
        """,
        (at, pod, f"uid-{pod}-{at.timestamp()}", json.dumps({})),
    )
    conn.commit()


def _post_summary(conn, **kwargs: Any) -> dict[str, Any]:
    _raw, summary, _pointers = builder.build_context(CLIENTS, conn, SCOPE, EXECUTED, now=NOW, **kwargs)
    return summary


@pytest.mark.db
def test_an_oom_kill_before_the_fix_is_not_counted_as_after_it(scratch_db):
    _oom(scratch_db, "payment-old", EXECUTED - datetime.timedelta(minutes=7))  # inside the old 10-minute lookback

    post = _post_summary(scratch_db, lookback=datetime.timedelta(0))

    assert feature_value(post, "oom_killed_count") == 0
    assert verification_engine.SYMPTOM_RECOVERY["memory_exhaustion"](post) is True


@pytest.mark.db
def test_an_oom_kill_after_the_fix_still_counts(scratch_db):
    _oom(scratch_db, "payment-old", EXECUTED + datetime.timedelta(minutes=2))

    post = _post_summary(scratch_db, lookback=datetime.timedelta(0))

    assert feature_value(post, "oom_killed_count") == 1
    assert verification_engine.SYMPTOM_RECOVERY["memory_exhaustion"](post) is False


@pytest.mark.db
def test_an_incident_window_still_looks_back_ten_minutes_by_default(scratch_db):
    """Detection windows are unchanged: they need the lead-up to an incident. Only verification drops it."""
    _oom(scratch_db, "payment-old", EXECUTED - datetime.timedelta(minutes=7))

    assert feature_value(_post_summary(scratch_db), "oom_killed_count") == 1


def test_the_verify_route_asks_for_a_window_that_starts_at_the_fix(monkeypatch):
    monkeypatch.delenv(window.ENV_VAR, raising=False)
    seen: dict[str, Any] = {}

    def fake_build_context(clients, conn, scope, detected_at, now=None, lookback=builder.LOOKBACK):
        seen["detected_at"] = detected_at
        seen["lookback"] = lookback
        return None, {}, None

    at = datetime.datetime.now(UTC) - datetime.timedelta(seconds=400)
    outcome = {
        "approval": {"decision": "approved", "actor_id": "ops"},
        "execution": {"applied": True, "executed_at": at.isoformat(), "action": "restart_pod", "target": "payment"},
        "pre_alerts": [],
    }
    _patch_console(monkeypatch, _ai_incident(remediation_outcome=outcome))
    monkeypatch.setattr(verification_engine, "verify_remediation", lambda *a, **k: {"remediation_verified": True})
    monkeypatch.setattr(remediation_repository, "record_verification", lambda *a, **k: None)
    monkeypatch.setattr(ui.context_builder, "build_context", fake_build_context)
    monkeypatch.setattr(ui, "context_clients", lambda: None)
    monkeypatch.setattr(ui, "_prometheus_client", lambda: None)
    monkeypatch.setattr(ui.triage, "active_alerts", lambda *a, **k: [])

    ui.verify_remediation_route("abc-123")

    assert seen["detected_at"] == at
    assert seen["lookback"] == datetime.timedelta(0)
