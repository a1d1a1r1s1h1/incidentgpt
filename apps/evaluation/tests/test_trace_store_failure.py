"""A trial during which the trace store failed measured partial evidence, and must not be scored.

Found in pilot P2 of the held-out campaign (docs/experiments/evaluation-validity.md, section 10): Tempo hit its memory
limit during TRIAL-7007, its searches failed for ninety seconds, and Core's context builder logged
`tempo baseline search failed` / `tempo incident search failed` and carried on without the trace-derived features. Three
of thirteen features still had values, so the empty-evidence guard (section 9) did not fire, and the AI's correct
abstention on thin evidence was recorded as ABSTAINED. An abstention is the system's judgement; here the system was
never given the evidence, so the trial is excluded as an apparatus failure instead, with the reason on the record.
"""
from __future__ import annotations

import datetime
import types
import uuid

import pytest
from evaluation import runner, trace_store
from evaluation.experiments import catalog
from evaluation.runner import HarnessConfig, LiveHarness
from incidentgpt import diagnosis

UTC = datetime.UTC
SINCE = datetime.datetime(2026, 12, 1, 6, 54, 53, tzinfo=UTC)

# What the Kubernetes log API returns with timestamps=True: RFC 3339 with nanoseconds, then Core's own line.
BEFORE = "2026-12-01T06:50:00.123456789Z ERROR:incidentgpt.context.builder:tempo baseline search failed"
BASELINE = "2026-12-01T06:57:50.500000000Z ERROR:incidentgpt.context.builder:tempo baseline search failed"
INCIDENT = "2026-12-01T06:58:10Z ERROR:incidentgpt.context.builder:tempo incident search failed"
SCOPE = "2026-12-01T06:58:20.000000001Z ERROR:incidentgpt.api.app:scope computation failed for incident 8a71d083"
UNRELATED = "2026-12-01T06:58:11.000000000Z INFO:uvicorn.access:127.0.0.1 - GET /health 200"


# --- reading failures out of Core's log -------------------------------------------------------------------------


def test_only_failure_lines_from_the_start_of_the_trial_are_kept():
    log = "\n".join([BEFORE, BASELINE, UNRELATED, INCIDENT, SCOPE])

    found = trace_store.failures_since(log, SINCE)

    assert [line.split(" ", 1)[0] for line in found] == [
        "2026-12-01T06:57:50.500000000Z",
        "2026-12-01T06:58:10Z",
        "2026-12-01T06:58:20.000000001Z",
    ]


def test_a_log_with_no_failure_has_none():
    assert trace_store.failures_since("\n".join([BEFORE, UNRELATED]), SINCE) == ()


def test_a_failure_line_with_no_readable_timestamp_is_kept_because_it_cannot_be_ruled_out():
    assert trace_store.failures_since("ERROR:incidentgpt.context.builder:tempo incident search failed", SINCE) != ()


def test_a_very_long_log_cannot_flood_the_record():
    log = "\n".join([BASELINE] * 5000)

    assert len(trace_store.failures_since(log, SINCE)) <= trace_store.MAX_LINES


# --- the reason that goes on the record -------------------------------------------------------------------------


def test_the_reason_names_the_count_the_window_and_that_it_is_the_apparatus():
    watch = trace_store.TraceStoreWatch(failures=trace_store.failures_since("\n".join([BASELINE, INCIDENT, SCOPE]), SINCE))

    reason = trace_store.exclusion_reason(watch)

    assert reason is not None
    assert "3" in reason and "06:57:50" in reason and "06:58:20" in reason
    assert "trace store" in reason and "apparatus" in reason
    assert "abstention" in reason


def test_a_clean_watch_gives_no_reason():
    assert trace_store.exclusion_reason(trace_store.TraceStoreWatch()) is None


def test_a_log_that_could_not_be_read_is_also_a_reason_because_completeness_cannot_be_confirmed():
    reason = trace_store.exclusion_reason(trace_store.TraceStoreWatch(unreadable="no running Core pod"))

    assert reason is not None
    assert "no running Core pod" in reason and "apparatus" in reason


# --- the harness reads Core's log -------------------------------------------------------------------------------


def _pod(name, phase="Running", deleting=False):
    return types.SimpleNamespace(
        metadata=types.SimpleNamespace(name=name, deletion_timestamp="2026-12-01T00:00:00Z" if deleting else None),
        status=types.SimpleNamespace(phase=phase),
    )


class FakeCoreV1:
    def __init__(self, pods, log="", error=None):
        self.pods, self.log, self.error = pods, log, error
        self.log_calls = []

    def list_namespaced_pod(self, namespace, **kwargs):
        assert namespace == "incidentgpt"
        return types.SimpleNamespace(items=self.pods)

    def read_namespaced_pod_log(self, name, namespace, **kwargs):
        self.log_calls.append((name, namespace, kwargs))
        if self.error:
            raise self.error
        return self.log


def _harness(core_v1):
    harness = LiveHarness.__new__(LiveHarness)
    harness.core_v1 = core_v1
    return harness


def test_the_harness_reads_the_running_core_pods_log_with_timestamps_for_the_trials_window(monkeypatch):
    core = FakeCoreV1([_pod("postgres-1"), _pod("incidentgpt-core-abc")], log="\n".join([BEFORE, BASELINE]))
    now = SINCE + datetime.timedelta(minutes=5)
    monkeypatch.setattr(runner, "_utcnow", lambda: now)

    watch = _harness(core).watch_trace_store(SINCE)

    assert len(watch.failures) == 1 and watch.unreadable is None
    (name, namespace, kwargs), = core.log_calls
    assert (name, namespace) == ("incidentgpt-core-abc", "incidentgpt")
    assert kwargs["timestamps"] is True
    assert kwargs["since_seconds"] >= 300  # at least the whole trial, with a margin


def test_a_terminating_or_pending_core_pod_is_not_the_one_to_read():
    core = FakeCoreV1([_pod("incidentgpt-core-old", deleting=True), _pod("incidentgpt-core-new"), _pod("incidentgpt-core-x", "Pending")])

    _harness(core).watch_trace_store(SINCE)

    assert core.log_calls[0][0] == "incidentgpt-core-new"


@pytest.mark.parametrize(
    "pods",
    [[_pod("postgres-1")], [_pod("incidentgpt-core-a"), _pod("incidentgpt-core-b")]],
    ids=["no core pod", "two core pods"],
)
def test_no_single_core_pod_means_the_log_is_unreadable_not_clean(pods):
    watch = _harness(FakeCoreV1(pods)).watch_trace_store(SINCE)

    assert watch.unreadable and not watch.failures


def test_an_api_error_reading_the_log_is_unreadable_not_clean():
    watch = _harness(FakeCoreV1([_pod("incidentgpt-core-abc")], error=RuntimeError("connection refused"))).watch_trace_store(SINCE)

    assert "connection refused" in (watch.unreadable or "")


# --- in the trial -----------------------------------------------------------------------------------------------

NOW = datetime.datetime(2026, 12, 1, 7, 0, tzinfo=UTC)
NO_DIAGNOSIS = {
    "decision": "no_diagnosis",
    "top_category": None,
    "top_score": 0.2173,
    "correlation_version": "1.2",
    "abstain_threshold": 0.35,
}
# The evidence TRIAL-7007 really had: three metric features with values, every trace-derived feature empty.
PARTIAL_SUMMARY = {
    "container_start_failures": {"value": 0, "sources": []},
    "cpu_throttled_pct": {"value": 0.0739, "sources": []},
    "cpu_usage_ratio": {"value": 0.117, "sources": []},
    "dependency_error_correlation": {"value": False, "sources": []},
    "downstream_error_origin": {"value": None, "sources": []},
    "downstream_latency_share": {"value": None, "sources": []},
    "memory_peak_ratio": {"value": 0.874, "sources": []},
    "oom_killed_count": {"value": 0, "sources": []},
    "p99_latency_delta": {"value": None, "sources": []},
    "log_excerpts": {"value": None, "sources": []},
}


def _incident():
    return {
        "incident_id": uuid.UUID(int=1),
        "fingerprint": "demo:inventory:dependency_outage:1",
        "detected_at": NOW,
        "enrichment_ticks": 4,
        "correlation_result": NO_DIAGNOSIS,
        "evidence_summary": PARTIAL_SUMMARY,
        "status": "open",
        "scope": {"deployment": "inventory"},
        "diagnosis": None,
    }


def _trial(monkeypatch, tmp_path, watch):
    monkeypatch.delenv(diagnosis.MODE_ENV, raising=False)
    monkeypatch.setattr(runner.time, "sleep", lambda seconds: None)
    harness = LiveHarness.__new__(LiveHarness)
    harness.config = HarnessConfig(
        database_url="postgresql://unused", core_url="http://unused", trials_dir=tmp_path, poll_interval_seconds=0
    )
    harness._last_fault_injected_at = None
    incidents = [_incident()]
    stubs = {
        "wait_for_previous_telemetry_to_age_out": lambda: {},
        "wait_for_quiet_window": lambda namespace, service: {"clean": True, "recent_fault_rows": 0, "recent_incidents": 0},
        "baseline_health_check": lambda namespace, service: {"healthy": True, "pods": []},
        "inject": lambda name, experiment: {"injection_status": {"injected": True}},
        "wait_for_correlation": lambda started, experiment: incidents,
        "_incidents_since": lambda started, namespace, service: incidents,
        "cleanup": lambda name, namespace: None,
        "freeze_snapshot": lambda incident_id: {"evidence_snapshot_id": "EVT-1", "snapshot_hash": "h"},
        "watch_trace_store": lambda since: watch,
    }
    for name, stub in stubs.items():
        monkeypatch.setattr(harness, name, stub, raising=False)
    return harness.run_trial(catalog.EXPERIMENTS["memory-exhaustion-100MB"], "TRIAL-9201")


def test_the_trial_that_had_three_features_but_no_trace_evidence_is_excluded_not_scored_as_an_abstention(monkeypatch, tmp_path):
    watch = trace_store.TraceStoreWatch(failures=trace_store.failures_since("\n".join([BASELINE, INCIDENT]), SINCE))

    record = _trial(monkeypatch, tmp_path, watch)

    assert record["excluded"] is True
    assert "trace store" in record["excluded_reason"]
    assert record["scoring"]["outcome"] != "PASS"


def test_a_trial_whose_core_log_could_not_be_read_is_excluded_too(monkeypatch, tmp_path):
    record = _trial(monkeypatch, tmp_path, trace_store.TraceStoreWatch(unreadable="no running Core pod"))

    assert record["excluded"] is True
    assert "no running Core pod" in record["excluded_reason"]


def test_a_trial_in_which_the_trace_store_stayed_up_is_not_excluded(monkeypatch, tmp_path):
    record = _trial(monkeypatch, tmp_path, trace_store.TraceStoreWatch())

    assert record["excluded"] is False
    assert record["excluded_reason"] is None
