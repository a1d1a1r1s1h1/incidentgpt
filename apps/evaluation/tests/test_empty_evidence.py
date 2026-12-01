"""A trial whose evidence is empty measured nothing, and must not be scored as an abstention.

Found in chunk 0 of the held-out campaign (docs/experiments/evaluation-validity.md, section 9): with Tempo down,
scope computation failed for every incident, so every evidence summary was empty and the correlation scored every
hypothesis 0.0. The harness recorded ABSTAINED for a fault that had really happened and that the same recipe had
passed under rules version 1.2. An abstention reads as "declined under weak evidence" (the system's judgement); an
empty summary means the correlation engine was never given anything to judge, so the trial is excluded as an
apparatus failure instead, with the reason on the record.
"""
from __future__ import annotations

import datetime
import uuid

import pytest
from evaluation import runner, trace_store
from evaluation.experiments import catalog
from evaluation.runner import HarnessConfig, LiveHarness, evidence_is_empty
from incidentgpt import diagnosis

NOW = datetime.datetime(2026, 11, 30, 22, 0, tzinfo=datetime.UTC)
NO_DIAGNOSIS = {
    "decision": "no_diagnosis",
    "top_category": None,
    "top_score": 0.0,
    "correlation_version": "1.2",
    "abstain_threshold": 0.35,
}


def _feature(value):
    return {"value": value, "sources": []}


# The summary the rehearsal trials actually received while Tempo was down.
EMPTY_SUMMARY = {
    "container_start_failures": _feature(0),
    "cpu_throttled_pct": _feature(None),
    "cpu_usage_ratio": _feature(None),
    "dependency_error_correlation": _feature(False),
    "deploy_symptom_lag_seconds": _feature(None),
    "downstream_error_origin": _feature(None),
    "downstream_latency_share": _feature(None),
    "error_rate_delta": _feature(None),
    "memory_peak_ratio": _feature(None),
    "oom_killed_count": _feature(0),
    "p99_latency_delta": _feature(None),
    "recent_deploy_diff": _feature(False),
    "restart_delta": _feature(None),
    "log_excerpts": _feature(None),
}


def test_the_summary_the_rehearsal_received_is_empty():
    assert evidence_is_empty(EMPTY_SUMMARY)


@pytest.mark.parametrize("summary", [None, {}])
def test_a_missing_summary_is_empty(summary):
    assert evidence_is_empty(summary)


def test_one_real_value_is_enough_evidence():
    assert not evidence_is_empty({**EMPTY_SUMMARY, "memory_peak_ratio": _feature(0.94)})


def test_a_healthy_pod_has_evidence_too():
    # A negative control reads a quiet cluster: ordinary non-zero metrics are evidence, even with no fault signal.
    assert not evidence_is_empty({**EMPTY_SUMMARY, "memory_peak_ratio": _feature(0.61), "cpu_usage_ratio": _feature(0.08)})


def test_log_excerpts_alone_are_not_evidence_for_the_rules():
    # The excerpts are for the AI to read; the correlation never scores on them (as the runbook query ignores them).
    assert evidence_is_empty({**EMPTY_SUMMARY, "log_excerpts": {"value": ["ERROR something"], "sources": []}})


# --- in the trial ----------------------------------------------------------------------------------------------


def _incident(summary):
    return {
        "incident_id": uuid.UUID(int=1),
        "fingerprint": "demo:payment-abc:memory_exhaustion:1",
        "detected_at": NOW,
        "enrichment_ticks": 4,
        "correlation_result": NO_DIAGNOSIS,
        "evidence_summary": summary,
        "status": "open",
        "scope": {"deployment": "payment"},
        "diagnosis": None,
    }


def _trial(monkeypatch, tmp_path, incidents):
    monkeypatch.delenv(diagnosis.MODE_ENV, raising=False)
    monkeypatch.setattr(runner.time, "sleep", lambda seconds: None)
    harness = LiveHarness.__new__(LiveHarness)
    harness.config = HarnessConfig(
        database_url="postgresql://unused", core_url="http://unused", trials_dir=tmp_path, poll_interval_seconds=0
    )
    harness._last_fault_injected_at = None
    stubs = {
        "wait_for_previous_telemetry_to_age_out": lambda: {},
        "wait_for_quiet_window": lambda namespace, service: {"clean": True, "recent_fault_rows": 0, "recent_incidents": 0},
        "baseline_health_check": lambda namespace, service: {"healthy": True, "pods": []},
        "inject": lambda name, experiment: {"injection_status": {"injected": True}},
        "wait_for_correlation": lambda started, experiment: incidents,
        "_incidents_since": lambda started, namespace, service: incidents,
        "cleanup": lambda name, namespace: None,
        "freeze_snapshot": lambda incident_id: {"evidence_snapshot_id": "EVT-1", "snapshot_hash": "h"},
        # These tests are about empty evidence, not the trace store: it stayed up.
        "watch_trace_store": lambda since: trace_store.TraceStoreWatch(),
    }
    for name, stub in stubs.items():
        monkeypatch.setattr(harness, name, stub, raising=False)
    return harness.run_trial(catalog.EXPERIMENTS["memory-exhaustion-100MB"], "TRIAL-9101")


def test_a_trial_with_empty_evidence_is_excluded_as_an_apparatus_failure(monkeypatch, tmp_path):
    record = _trial(monkeypatch, tmp_path, [_incident(EMPTY_SUMMARY)])

    assert record["excluded"] is True
    assert "evidence" in record["excluded_reason"]
    assert "apparatus" in record["excluded_reason"]


def test_a_trial_with_real_evidence_is_not_excluded(monkeypatch, tmp_path):
    record = _trial(monkeypatch, tmp_path, [_incident({**EMPTY_SUMMARY, "oom_killed_count": _feature(3)})])

    assert record["excluded"] is False
    assert record["excluded_reason"] is None


def test_a_trial_that_opened_no_incident_is_still_no_detection_not_an_evidence_failure(monkeypatch, tmp_path):
    record = _trial(monkeypatch, tmp_path, [])

    assert record["scoring"]["outcome"] == "NO_DETECTION"
    assert record["excluded"] is False
