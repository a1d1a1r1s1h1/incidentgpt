"""The console when the AI makes the diagnosis (ADR-010): the plan, the verification, the pages.

Rules mode is pinned by the existing UI tests; this is the AI half. The plan an operator is asked to approve,
and the category a fix is verified against, must be the effective diagnosis's, never a rules category the AI
disagreed with.
"""
from __future__ import annotations

import datetime

import pytest
from incidentgpt import diagnosis, triage
from incidentgpt.api import ui
from incidentgpt.detector import repository
from incidentgpt.reasoning import repository as reasoning_repository
from incidentgpt.remediation import repository as remediation_repository
from incidentgpt.verification import engine as verification_engine
from test_diagnosis import ai_record, fallback
from test_ui_shadow import INCIDENT, _Connection


class _Commits(_Connection):
    def commit(self):
        pass


def _patch_console(monkeypatch, incident):
    monkeypatch.setattr(ui.db, "get_connection", lambda: _Commits())
    monkeypatch.setattr(repository, "get_incident", lambda conn, incident_id: incident)
    monkeypatch.setattr(repository, "lock_incident", lambda conn, incident_id: True)
    monkeypatch.setattr(remediation_repository, "count_remediation_attempts", lambda conn, incident_id: 0)
    monkeypatch.setattr(reasoning_repository, "latest_shadow", lambda conn, incident_id: None)

    def no_cluster():
        raise RuntimeError("no cluster in tests")

    monkeypatch.setattr(ui, "apps_v1", no_cluster)


def _ai_incident(**overrides):
    return {**INCIDENT, "diagnosis": ai_record(), **overrides}


# --- the plan ------------------------------------------------------------------------------------


def test_plan_and_policy_uses_ai_category(monkeypatch):
    _patch_console(monkeypatch, None)
    plan, policy, attempts = ui._plan_and_policy(_Commits(), _ai_incident())
    # The rules said memory_exhaustion (restart_pod); the AI said cpu_throttling (scale_replicas).
    assert plan["action"] == "scale_replicas"
    assert attempts == 0


def test_plan_and_policy_pending_has_no_action(monkeypatch):
    monkeypatch.setenv(diagnosis.MODE_ENV, "ai")
    _patch_console(monkeypatch, None)
    plan, _policy, _attempts = ui._plan_and_policy(_Commits(), {**INCIDENT, "diagnosis": None})
    assert plan["action"] is None


def test_plan_and_policy_for_an_ai_abstention_has_no_action(monkeypatch):
    _patch_console(monkeypatch, None)
    abstained = ai_record(status="abstained", category=None)
    plan, _policy, _attempts = ui._plan_and_policy(_Commits(), _ai_incident(diagnosis=abstained))
    assert plan["action"] is None


# --- verification ----------------------------------------------------------------------------------


def test_verify_route_uses_effective_category(monkeypatch):
    executed = {
        "approval": {"decision": "approved", "actor_id": "ops"},
        "execution": {"applied": True, "executed_at": "2026-10-21T20:10:00+00:00"},
        "pre_alerts": [],
    }
    _patch_console(monkeypatch, _ai_incident(remediation_outcome=executed))
    seen = {}

    def fake_verify(category, *args, **kwargs):
        seen["category"] = category
        return {"remediation_verified": True}

    monkeypatch.setattr(verification_engine, "verify_remediation", fake_verify)
    monkeypatch.setattr(remediation_repository, "record_verification", lambda *a, **k: None)
    monkeypatch.setattr(ui.context_builder, "build_context", lambda *a, **k: (None, {}, None))
    monkeypatch.setattr(ui, "context_clients", lambda: None)
    monkeypatch.setattr(ui, "_prometheus_client", lambda: None)
    monkeypatch.setattr(ui.triage, "active_alerts", lambda *a, **k: [])

    ui.verify_remediation_route("abc-123")

    assert seen["category"] == "cpu_throttling"


# --- the pages ---------------------------------------------------------------------------------------


def _detail(monkeypatch, incident):
    _patch_console(monkeypatch, incident)
    return ui.incident_detail("abc-123").body.decode("utf-8")


def test_detail_page_shows_the_ai_label(monkeypatch):
    html = _detail(monkeypatch, _ai_incident())
    assert "cpu_throttling" in html
    assert "AI diagnosis" in html


def test_detail_page_shows_the_fallback_label(monkeypatch):
    html = _detail(monkeypatch, {**INCIDENT, "diagnosis": fallback("timeout")})
    assert "rules (AI unavailable)" in html


def test_detail_page_in_rules_mode_has_no_source_label(monkeypatch):
    html = _detail(monkeypatch, dict(INCIDENT))
    assert "AI diagnosis" not in html and "rules (AI" not in html


def _workspace(monkeypatch, incident):
    _patch_console(monkeypatch, incident)
    return ui.investigation_workspace("abc-123").body.decode("utf-8")


def test_workspace_shows_the_ai_reasoning_and_source(monkeypatch):
    html = _workspace(monkeypatch, _ai_incident())
    assert "Throttling is at 90 percent." in html
    assert "AI diagnosis (lovable-gateway:google/gemini-3.8-flash)" in html
    assert "0.85" in html


def test_workspace_in_rules_mode_still_says_llm_not_enabled(monkeypatch):
    html = _workspace(monkeypatch, dict(INCIDENT))
    assert "n/a - LLM not enabled" in html


# In `ai` mode "LLM not enabled" is false. With no confidence to show, the page says why, in the
# diagnosis's own label: the AI did not run, is still reasoning, or abstained.


@pytest.mark.parametrize(
    "record, text",
    [
        (fallback("not_run"), "n/a - rules (AI did not run)"),
        (fallback("timeout"), "n/a - rules (AI unavailable)"),
        (ai_record(status="abstained", category=None, confidence=None), "n/a - AI abstained"),
        (ai_record(confidence=None), "n/a - confidence not reported"),
    ],
)
def test_workspace_in_ai_mode_says_why_there_is_no_confidence(monkeypatch, record, text):
    html = _workspace(monkeypatch, {**INCIDENT, "diagnosis": record})
    assert text in html
    assert "LLM not enabled" not in html


def test_workspace_in_ai_mode_says_the_ai_is_reasoning_while_it_is(monkeypatch):
    monkeypatch.setenv(diagnosis.MODE_ENV, "ai")
    html = _workspace(monkeypatch, {**INCIDENT, "diagnosis": None})
    assert "n/a - the AI is reasoning" in html
    assert "LLM not enabled" not in html


def _row(**overrides):
    row = {
        "incident_id": "abc-123",
        "fingerprint": "demo:payment:memory_exhaustion:29818005",
        "status": "open",
        "detected_at": datetime.datetime(2026, 10, 21, 20, 0, tzinfo=datetime.UTC),
        "workload": "payment",
        "diagnosis": "memory_exhaustion",
        "rules_category": "memory_exhaustion",
        "decision": "candidate",
        "ai_diagnosis": None,
        "enrichment_ticks": 4,
        "top_score": "0.77",
        "pipeline_version": "1.2",
        "remediation_plan": None,
    }
    row.update(overrides)
    return row


def _list_page(monkeypatch, rows):
    monkeypatch.setattr(ui.db, "get_connection", lambda: _Commits())
    monkeypatch.setattr(repository, "list_incidents", lambda conn, limit=100: rows)
    return ui.incident_list().body.decode("utf-8")


def test_list_page_shows_an_ai_abstention_as_abstained(monkeypatch):
    abstained = ai_record(status="abstained", category=None)
    html = _list_page(monkeypatch, [_row(ai_diagnosis=abstained)])
    assert "pill abstain" in html
    assert "pill diag" not in html


def test_list_page_in_ai_mode_says_the_ai_makes_the_diagnosis(monkeypatch):
    monkeypatch.setenv(diagnosis.MODE_ENV, "ai")
    html = _list_page(monkeypatch, [_row(ai_diagnosis=ai_record())])
    assert "AI diagnosis" in html
    assert "no LLM" not in html


def test_list_page_in_rules_mode_keeps_its_wording(monkeypatch):
    html = _list_page(monkeypatch, [_row()])
    assert "no LLM and no retrieval are involved" in html


def test_list_sql_selects_the_raw_parts():
    class Cursor:
        def __init__(self):
            self.sql = ""

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def execute(self, sql, params=()):
            self.sql = " ".join(sql.split())

        def fetchall(self):
            return []

    cursor = Cursor()

    class Conn:
        def cursor(self, row_factory=None):
            return cursor

    repository.list_incidents(Conn(), limit=5)
    assert "diagnosis AS ai_diagnosis" in cursor.sql
    assert "correlation_result->>'top_category' AS rules_category" in cursor.sql
    # The rules-mode alias is kept so rows read exactly as before.
    assert "correlation_result->>'top_category' AS diagnosis" in cursor.sql


def test_dashboard_card_shows_ai_confidence_and_cause():
    [row] = triage.with_effective_diagnosis([_row(ai_diagnosis=ai_record())], mode="ai")
    html = ui._dashboard_incident_card(row)
    assert "0.85" in html
    assert "held back by its CPU limit" in html


def _card(mode, **row):
    [item] = triage.with_effective_diagnosis([_row(**row)], mode=mode)
    return ui._dashboard_incident_card(item)


@pytest.mark.parametrize(
    "mode, row, text",
    [
        ("ai", {"ai_diagnosis": fallback("not_run")}, "n/a - rules (AI did not run)"),
        ("ai", {"ai_diagnosis": fallback("timeout")}, "n/a - rules (AI unavailable)"),
        ("ai", {"ai_diagnosis": None}, "n/a - the AI is reasoning"),
        (
            "ai",
            {"ai_diagnosis": ai_record(status="abstained", category=None, confidence=None)},
            "n/a - AI abstained",
        ),
    ],
)
def test_dashboard_card_in_ai_mode_says_why_there_is_no_confidence(mode, row, text):
    html = _card(mode, **row)
    assert text in html
    assert "LLM reasoning not enabled" not in html


def test_dashboard_card_in_rules_mode_keeps_its_wording_because_it_is_true_there():
    assert "n/a (LLM reasoning not enabled)" in _card("rules")


@pytest.mark.parametrize(
    "record, text",
    [
        (None, "the AI is still reasoning"),
        (ai_record(status="abstained", category=None), "the AI chose not to name a cause"),
        (
            ai_record(status="proposed", category=None, proposed_cause="dns_failure"),
            "the AI proposes a cause this system has no remediation for",
        ),
    ],
)
def test_dashboard_card_says_why_there_is_no_cause(record, text):
    [row] = triage.with_effective_diagnosis([_row(ai_diagnosis=record)], mode="ai")
    assert text in ui._dashboard_incident_card(row)


def test_with_effective_diagnosis_carries_the_ai_confidence():
    [row] = triage.with_effective_diagnosis([_row(ai_diagnosis=ai_record())], mode="ai")
    assert row["reasoning_confidence"] == 0.85
    [rules_row] = triage.with_effective_diagnosis([_row()], mode="rules")
    assert rules_row.get("reasoning_confidence") is None
