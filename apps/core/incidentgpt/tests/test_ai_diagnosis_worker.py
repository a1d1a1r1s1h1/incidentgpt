"""The worker's `ai` mode (ADR-010): the shadow worker, writing the diagnosis instead of only an event.

Same stand-ins as the shadow worker's tests: a scripted model and a recording connection. What is checked is
the contract that matters here -- which incidents it asks for, what it writes for each kind of answer, and
that a model that is down, or refuses, never leaves an incident stuck or wrongly marked.
"""
from __future__ import annotations

import httpx
import pytest
from incidentgpt.reasoning import repository, shadow
from incidentgpt.reasoning.engine import ReasoningEngine
from test_reasoning_shadow import INCIDENT, RecordingConnection, _Counting, _Down, _engine, _refused, _submit

SETTINGS = shadow.Settings(mode="ai")


def _run(monkeypatch, engine, *, incidents=(INCIDENT,), recorded=True):
    """Process `incidents` in ai mode. Returns the connection, how many were attempted, every diagnosis
    write (incident id, record, plan) and the keyword arguments the eligibility query was given."""
    conn = RecordingConnection()
    asked: dict = {}
    written: list = []

    def eligible(conn, **kwargs):
        asked.update(kwargs)
        return list(incidents)

    def write(conn, incident_id, record, plan):
        written.append((incident_id, record, plan))
        return recorded

    monkeypatch.setattr(repository, "list_eligible", eligible)
    monkeypatch.setattr(repository, "record_ai_diagnosis", write)
    attempted = shadow.process_once(engine, conn, SETTINGS, emit=lambda _: None)
    return conn, attempted, written, asked


# --- the switch ------------------------------------------------------------------------------------


def test_ai_mode_is_a_setting_that_writes_the_diagnosis():
    ai = shadow.settings_from_env({"INCIDENTGPT_REASONING": "ai"})
    assert (ai.enabled, ai.writes_diagnosis) == (True, True)
    beside = shadow.settings_from_env({"INCIDENTGPT_REASONING": "shadow"})
    assert (beside.enabled, beside.writes_diagnosis) == (True, False)
    for off in ("", "on", "aii", "diagnose", "true"):
        assert shadow.settings_from_env({"INCIDENTGPT_REASONING": off}).enabled is False, off


def test_ai_mode_refuses_to_start_when_the_core_mode_is_rules(monkeypatch, capsys):
    monkeypatch.setenv("INCIDENTGPT_REASONING", "ai")
    monkeypatch.delenv("INCIDENTGPT_DIAGNOSIS_MODE", raising=False)
    monkeypatch.setenv("DATABASE_URL", "postgresql://example/none")
    assert shadow.main([]) == 2
    assert "INCIDENTGPT_DIAGNOSIS_MODE" in capsys.readouterr().err


def test_ai_mode_starts_when_both_knobs_agree(monkeypatch, capsys):
    monkeypatch.setenv("INCIDENTGPT_REASONING", "ai")
    monkeypatch.setenv("INCIDENTGPT_DIAGNOSIS_MODE", "ai")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    # Past the mode check, it stops for the next missing thing: the database.
    assert shadow.main([]) == 2
    assert "DATABASE_URL" in capsys.readouterr().err


# --- what it asks for ------------------------------------------------------------------------------


def test_ai_mode_asks_for_incidents_that_still_have_no_diagnosis(monkeypatch):
    _, _, _, asked = _run(monkeypatch, _engine(_submit()))
    assert asked["writes_diagnosis"] is True


def test_shadow_mode_does_not_ask_for_that(monkeypatch):
    asked: dict = {}
    monkeypatch.setattr(repository, "list_eligible", lambda conn, **kwargs: asked.update(kwargs) or [])
    shadow.process_once(_engine(_submit()), RecordingConnection(), shadow.Settings(mode="shadow"))
    assert asked["writes_diagnosis"] is False


# --- what it writes --------------------------------------------------------------------------------


def test_ai_mode_writes_diagnosis_and_shadow_event(monkeypatch):
    conn, attempted, written, _ = _run(monkeypatch, _engine(_submit()))
    assert attempted == 1
    ((event_type, payload),) = conn.events()
    assert event_type == "reasoning_shadow" and payload["mode"] == "ai"
    ((incident_id, record, plan),) = written
    assert incident_id == INCIDENT["incident_id"]
    assert (record["status"], record["category"], record["fallback_reason"]) == ("diagnosed", "memory_exhaustion", None)
    assert plan["action"] == "restart_pod"
    assert conn.commits == 2  # the read transaction, then the event and the diagnosis together


def test_ai_mode_ungrounded_answer_writes_ungrounded_fallback(monkeypatch):
    bad = _submit(supporting_evidence=["k8s_resource_event:999"])
    conn, _, written, _ = _run(monkeypatch, _engine(bad, bad))
    ((_, record, plan),) = written
    assert (record["status"], record["fallback_reason"], record["category"]) == (
        "fallback", "ungrounded", "memory_exhaustion"
    )
    assert plan["action"] == "restart_pod"  # the rules' plan, labelled as the rules'
    assert [event_type for event_type, _ in conn.events()] == ["reasoning_shadow"]  # the detail is kept


def test_ai_mode_abstain_writes_abstained_and_clears_plan(monkeypatch):
    abstain = _submit(
        decision="abstain",
        selected_hypothesis=None,
        alternative_hypothesis=None,
        supporting_evidence=[],
        reasoning_confidence=0.2,
        needs_more_data=True,
        rationale="Not enough evidence.",
    )
    _, _, written, _ = _run(monkeypatch, _engine(abstain))
    ((_, record, plan),) = written
    assert (record["status"], record["category"], record["fallback_reason"]) == ("abstained", None, None)
    assert plan["action"] is None


def test_ai_mode_propose_new_has_no_plan(monkeypatch):
    _, _, written, _ = _run(
        monkeypatch, _engine(_submit(decision="propose_new", selected_hypothesis="dns_failure"))
    )
    ((_, record, plan),) = written
    assert (record["status"], record["proposed_cause"], record["category"]) == ("proposed", "dns_failure", None)
    assert plan["action"] is None


def test_a_late_answer_that_lost_the_race_is_still_committed_as_an_event(monkeypatch):
    # record_ai_diagnosis reports False when the diagnosis was already written (first write wins); the
    # audit event is kept and nothing raises.
    conn, attempted, written, _ = _run(monkeypatch, _engine(_submit()), recorded=False)
    assert attempted == 1 and len(written) == 1
    assert [event_type for event_type, _ in conn.events()] == ["reasoning_shadow"]
    assert conn.commits == 2


# --- failures --------------------------------------------------------------------------------------


def test_the_first_failure_is_recorded_and_the_incident_stays_open_for_a_retry(monkeypatch):
    engine = ReasoningEngine(_Down(httpx.ConnectError("down")))
    conn, _, written, _ = _run(monkeypatch, engine, incidents=({**INCIDENT, "failures": 0},))
    assert [event_type for event_type, _ in conn.events()] == ["reasoning_shadow_failed"]
    assert written == []


def test_ai_mode_second_failure_writes_ai_failed_fallback(monkeypatch):
    engine = ReasoningEngine(_Down(httpx.ConnectError("down")))
    conn, _, written, _ = _run(monkeypatch, engine, incidents=({**INCIDENT, "failures": 1},))
    assert [event_type for event_type, _ in conn.events()] == ["reasoning_shadow_failed"]
    ((_, record, plan),) = written
    assert (record["status"], record["fallback_reason"], record["category"]) == (
        "fallback", "ai_failed", "memory_exhaustion"
    )
    assert plan["action"] == "restart_pod"


def test_ai_mode_provider_refused_records_nothing(monkeypatch):
    provider = _Counting(_refused())
    second = {**INCIDENT, "incident_id": INCIDENT["incident_id"].__class__(int=2)}
    conn = RecordingConnection()
    written: list = []
    monkeypatch.setattr(repository, "list_eligible", lambda conn, **kwargs: [INCIDENT, second])
    monkeypatch.setattr(repository, "record_ai_diagnosis", lambda *args: written.append(args) or True)
    with pytest.raises(shadow.providers.ProviderRefused):
        shadow.process_once(ReasoningEngine(provider), conn, SETTINGS, emit=lambda _: None)
    assert provider.attempts == 1
    assert conn.events() == [] and written == []
    assert conn.rollbacks >= 1


def test_a_dry_run_in_ai_mode_prints_the_record_it_would_write_and_writes_nothing(monkeypatch):
    conn = RecordingConnection()
    out: list[str] = []
    monkeypatch.setattr(repository, "list_eligible", lambda conn, **kwargs: [INCIDENT])
    monkeypatch.setattr(repository, "record_ai_diagnosis", lambda *args: pytest.fail("wrote in a dry run"))
    shadow.process_once(_engine(_submit()), conn, SETTINGS, dry_run=True, emit=out.append)
    assert conn.statements == []
    assert '"would_write_diagnosis"' in out[0] and '"status": "diagnosed"' in out[0]
