"""A trial records the diagnosis the incident actually had, and the configuration that made it (ADR-010).

In rules mode nothing changes: the record is `rules_only`, scored on the rules' conclusion. In ai mode the
harness waits (bounded) for the effective diagnosis, scores that, and says so: `full`, with the provider and
model, or a labelled fallback to the rules with its reason. A trial must never say `rules_only` when the AI
decided, and never score the rules' category when the AI abstained.
"""
from __future__ import annotations

import datetime
import json
import uuid

import pytest
from evaluation import runner, trace_store
from evaluation.experiments import catalog
from evaluation.replay.configurations import _from_diagnosis
from evaluation.runner import HarnessConfig, LiveHarness
from incidentgpt import diagnosis

NOW = datetime.datetime(2026, 10, 26, 20, 0, tzinfo=datetime.UTC)
RULES = {
    "decision": "candidate",
    "top_category": "memory_exhaustion",
    "top_score": 0.77,
    "correlation_version": "1.2",
    "abstain_threshold": 0.35,
}


def ai_record(**overrides):
    record = {
        "schema": 1,
        "status": "diagnosed",
        "category": "memory_exhaustion",
        "proposed_cause": None,
        "decision": "confirm_candidate",
        "rationale": "Five OOM kills.",
        "confidence": 0.9,
        "grounded": True,
        "provider": "lovable-gateway",
        "model": "google/gemini-3.8-flash",
        "generated_at": NOW.isoformat(),
        "fallback_reason": None,
    }
    record.update(overrides)
    return record


def incident(ai=None):
    return {
        "incident_id": uuid.UUID(int=1),
        "fingerprint": "demo:payment-abc:memory_exhaustion:1",
        "detected_at": NOW,
        "enrichment_ticks": 4,
        "correlation_result": RULES,
        # A real incident has evidence: one with none is an apparatus failure and is excluded (test_empty_evidence).
        "evidence_summary": {"oom_killed_count": {"value": 5, "sources": []}},
        "status": "open",
        "scope": {"deployment": "payment"},
        "diagnosis": ai,
    }


def make_harness(monkeypatch, tmp_path, incidents, *, wait=0, reread=None):
    monkeypatch.setattr(runner.time, "sleep", lambda seconds: None)
    harness = LiveHarness.__new__(LiveHarness)
    harness.config = HarnessConfig(
        database_url="postgresql://unused",
        core_url="http://unused",
        trials_dir=tmp_path,
        poll_interval_seconds=0,
        diagnosis_wait_seconds=wait,
    )
    harness._last_fault_injected_at = None
    stubs = {
        "wait_for_previous_telemetry_to_age_out": lambda: {},
        "wait_for_quiet_window": lambda namespace, service: {
            "clean": True,
            "recent_fault_rows": 0,
            "recent_incidents": 0,
        },
        "baseline_health_check": lambda namespace, service: {"healthy": True, "pods": []},
        "inject": lambda name, experiment: {"injection_status": {"injected": True}},
        "wait_for_correlation": lambda started, experiment: incidents,
        "_incidents_since": lambda started, namespace, service: incidents,
        "cleanup": lambda name, namespace: None,
        "freeze_snapshot": lambda incident_id: {"evidence_snapshot_id": "EVT-1", "snapshot_hash": "h"},
        # These tests are about the diagnosis, not the trace store: it stayed up.
        "watch_trace_store": lambda since: trace_store.TraceStoreWatch(),
        "_incident_row": lambda incident_id: reread,
    }
    for name, stub in stubs.items():
        monkeypatch.setattr(harness, name, stub, raising=False)
    return harness


def trial(monkeypatch, tmp_path, incidents, *, mode="rules", wait=0, reread=None):
    if mode == "ai":
        monkeypatch.setenv(diagnosis.MODE_ENV, "ai")
    else:
        monkeypatch.delenv(diagnosis.MODE_ENV, raising=False)
    harness = make_harness(monkeypatch, tmp_path, incidents, wait=wait, reread=reread)
    return harness.run_trial(catalog.EXPERIMENTS["memory-exhaustion-80MB"], "TRIAL-9001")


# --- rules mode: unchanged -----------------------------------------------------------------------


def test_rules_mode_trial_record_is_rules_only_and_unchanged(monkeypatch, tmp_path):
    record = trial(monkeypatch, tmp_path, [incident()])
    assert record["pipeline"] == {
        "configuration": "rules_only",
        "diagnosis_mode": "rules",
        "diagnosis_source": "rules",
        "diagnosis_label": "rules",
        "fallback_reason": None,
        "provider": None,
        "model": None,
        "correlation_version": "1.2",
        "abstain_threshold": 0.35,
        # The rules never read the incident memory, so the gate's rules_only trials say it was not in play.
        "case_library": {"memory": False, "offered": [], "unavailable": None, "as_of": None, "available": 0},
    }
    assert record["scoring"]["outcome"] == "PASS"
    assert record["correlation_result"] == RULES
    assert record["excluded"] is False
    # And it is on disk, as a gate trial always was.
    assert json.loads((tmp_path / "TRIAL-9001.json").read_text())["pipeline"]["configuration"] == "rules_only"


def test_a_trial_with_no_incident_is_still_rules_only(monkeypatch, tmp_path):
    record = trial(monkeypatch, tmp_path, [])
    assert record["pipeline"]["configuration"] == "rules_only"
    assert record["scoring"]["outcome"] == "NO_DETECTION"


# --- ai mode -------------------------------------------------------------------------------------


def test_ai_mode_trial_record_says_full_with_model(monkeypatch, tmp_path):
    record = trial(monkeypatch, tmp_path, [incident(ai_record())], mode="ai")
    pipeline = record["pipeline"]
    assert (pipeline["configuration"], pipeline["diagnosis_mode"], pipeline["diagnosis_source"]) == (
        "full", "ai", "ai"
    )
    assert (pipeline["provider"], pipeline["model"]) == ("lovable-gateway", "google/gemini-3.8-flash")
    assert pipeline["diagnosis_label"] == "AI diagnosis" and pipeline["fallback_reason"] is None
    assert record["scoring"]["outcome"] == "PASS"
    assert record["correlation_result"] == RULES  # the rules' own conclusion is still recorded


def test_trial_record_states_case_library_in_ai_mode(monkeypatch, tmp_path):
    """A trial the AI diagnosed with the incident memory in front of it says so, and which cases it was shown,
    so a result with memory is never mistaken for one without (ADR-011)."""
    cases = {"offered": ["a:1", "b:2"], "unavailable": None, "as_of": "2026-10-26T19:00:00+00:00", "available": 8}
    record = trial(monkeypatch, tmp_path, [incident(ai_record(cases=cases))], mode="ai")
    assert record["pipeline"]["case_library"] == {
        "memory": True,
        "offered": ["a:1", "b:2"],
        "unavailable": None,
        "as_of": "2026-10-26T19:00:00+00:00",
        "available": 8,
    }


def test_trial_record_says_when_the_past_could_not_be_read(monkeypatch, tmp_path):
    cases = {"offered": [], "unavailable": "OperationalError: connection lost", "as_of": "2026-10-26T19:00:00+00:00", "available": 0}
    record = trial(monkeypatch, tmp_path, [incident(ai_record(cases=cases))], mode="ai")
    library = record["pipeline"]["case_library"]
    assert library["memory"] is True and library["unavailable"] == "OperationalError: connection lost"


def test_trial_record_case_library_empty_in_rules_mode(monkeypatch, tmp_path):
    record = trial(monkeypatch, tmp_path, [incident()])
    assert record["pipeline"]["case_library"] == {
        "memory": False, "offered": [], "unavailable": None, "as_of": None, "available": 0,
    }


def test_a_fallback_to_the_rules_did_not_use_the_memory(monkeypatch, tmp_path):
    fallback = ai_record(status="fallback", fallback_reason="timeout", grounded=False)
    record = trial(monkeypatch, tmp_path, [incident(fallback)], mode="ai")
    assert record["pipeline"]["case_library"]["memory"] is False


def test_ai_fallback_is_recorded_as_rules_source_with_reason(monkeypatch, tmp_path):
    fallback = ai_record(status="fallback", fallback_reason="timeout", grounded=False)
    record = trial(monkeypatch, tmp_path, [incident(fallback)], mode="ai")
    pipeline = record["pipeline"]
    assert (pipeline["configuration"], pipeline["diagnosis_mode"], pipeline["diagnosis_source"]) == (
        "rules_only", "ai", "rules"
    )
    assert (pipeline["fallback_reason"], pipeline["diagnosis_label"]) == ("timeout", "rules (AI unavailable)")
    assert record["scoring"]["outcome"] == "PASS"  # scored on the rules' category, which it labels as such


def test_ai_abstention_scores_as_abstained_not_rules_category(monkeypatch, tmp_path):
    abstained = ai_record(status="abstained", category=None, decision="abstain")
    record = trial(monkeypatch, tmp_path, [incident(abstained)], mode="ai")
    assert record["scoring"]["outcome"] == "ABSTAINED"
    assert record["scoring"]["predicted_category"] is None
    assert record["pipeline"]["configuration"] == "full"


def test_ai_wrong_category_fails_even_though_the_rules_were_right(monkeypatch, tmp_path):
    wrong = ai_record(category="cpu_throttling", decision="select_alternate")
    record = trial(monkeypatch, tmp_path, [incident(wrong)], mode="ai")
    assert record["scoring"]["outcome"] == "FAIL"
    assert record["scoring"]["predicted_category"] == "cpu_throttling"


def test_pending_after_wait_excludes_trial(monkeypatch, tmp_path):
    record = trial(monkeypatch, tmp_path, [incident()], mode="ai", wait=0, reread=incident())
    assert record["excluded"] is True
    assert "still pending" in record["excluded_reason"]


def test_the_harness_picks_up_an_answer_that_arrives_while_it_waits(monkeypatch, tmp_path):
    answered = incident(ai_record())
    record = trial(monkeypatch, tmp_path, [incident()], mode="ai", wait=30, reread=answered)
    assert record["pipeline"]["diagnosis_source"] == "ai"
    assert record["excluded"] is False


def test_rules_mode_never_waits_for_a_diagnosis(monkeypatch, tmp_path):
    waited = []
    monkeypatch.setattr(runner.time, "sleep", lambda seconds: waited.append(seconds))
    monkeypatch.delenv(diagnosis.MODE_ENV, raising=False)
    harness = make_harness(monkeypatch, tmp_path, [incident()], wait=300)
    monkeypatch.setattr(runner.time, "sleep", lambda seconds: waited.append(seconds))
    no_correlation = {**incident(), "correlation_result": None}
    eff = harness.wait_for_effective_diagnosis(no_correlation)
    assert eff.state == "pending" and waited == []


# --- scoring shapes ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "record, replayed",
    [
        (ai_record(), {"decision": "confirm_candidate", "selected_hypothesis": "memory_exhaustion"}),
        (
            ai_record(status="proposed", category=None, proposed_cause="dns_failure"),
            {"decision": "propose_new", "selected_hypothesis": "dns_failure"},
        ),
        (
            ai_record(status="abstained", category=None),
            {"decision": "abstain", "selected_hypothesis": None},
        ),
    ],
)
def test_the_prediction_is_scored_exactly_as_the_replay_rows_score_it(record, replayed):
    eff = diagnosis.effective_diagnosis(mode="ai", ai=record, correlation=RULES, converged=True)
    assert diagnosis.prediction_of(eff) == _from_diagnosis(replayed)["correlation_result"]


# --- the query -----------------------------------------------------------------------------------


def test_the_incident_query_selects_what_the_effective_diagnosis_reads(monkeypatch, tmp_path):
    seen = {}

    class Cursor:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def execute(self, sql, params=()):
            seen["sql"] = " ".join(sql.split())

        def fetchall(self):
            return []

    class Conn:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def cursor(self):
            return Cursor()

    monkeypatch.setattr(runner.psycopg, "connect", lambda *a, **k: Conn())
    harness = make_harness(monkeypatch, tmp_path, [])
    LiveHarness._incidents_since(harness, NOW, "demo", "payment")
    assert "diagnosis" in seen["sql"] and "status" in seen["sql"] and "scope" in seen["sql"]
