import datetime

from incidentgpt.context import evidence
from incidentgpt.context.schemas import RawEvidence

DETECTED_AT = datetime.datetime(2026, 9, 9, 12, 0, 0, tzinfo=datetime.timezone.utc)
WINDOW_START = DETECTED_AT - datetime.timedelta(minutes=10)
WINDOW_END = DETECTED_AT + datetime.timedelta(minutes=2)


def _ns(offset_seconds: float) -> str:
    return str(int((DETECTED_AT + datetime.timedelta(seconds=offset_seconds)).timestamp() * 1e9))


def _pod_row(row_id, reason=None, restart_count=0, offset_seconds=0):
    return {
        "id": row_id,
        "timestamp": DETECTED_AT + datetime.timedelta(seconds=offset_seconds),
        "resource_kind": "Pod",
        "resource_name": "payment-abc",
        "reason": reason,
        "observed_state": {"container_statuses": [{"name": "payment", "restart_count": restart_count}]},
    }


def _prom(name, values):
    return {name: {"data": {"result": [{"metric": {}, "values": values}]}}}


def test_oom_killed_count_counts_and_references_rows():
    rows = [_pod_row(1, "OOMKilled"), _pod_row(2), _pod_row(3, "OOMKilled")]
    feature = evidence.extract_oom_killed_count(rows)
    assert feature["value"] == 2
    assert feature["evidence_refs"] == ["k8s_resource_event:1", "k8s_resource_event:3"]


def test_restart_delta_uses_min_and_max_observations():
    rows = [_pod_row(1, restart_count=2), _pod_row(2, restart_count=5)]
    feature = evidence.extract_restart_delta(rows)
    assert feature["value"] == 3
    assert feature["detail"] == {"min": 2, "max": 5}
    assert set(feature["evidence_refs"]) == {"k8s_resource_event:1", "k8s_resource_event:2"}


def test_restart_delta_without_pod_rows_is_none():
    assert evidence.extract_restart_delta([])["value"] is None


def test_memory_peak_ratio_takes_max_and_references_query():
    metrics = _prom("memory_ratio", [[1, "0.61"], [2, "0.98"], [3, "0.72"]])
    feature = evidence.extract_memory_peak_ratio(metrics)
    assert feature["value"] == 0.98
    assert feature["evidence_refs"] == ["prometheus:memory_ratio"]


def test_memory_peak_ratio_without_data_has_no_refs():
    feature = evidence.extract_memory_peak_ratio({})
    assert feature["value"] is None
    assert feature["evidence_refs"] == []


def test_cpu_throttled_pct_takes_max():
    metrics = _prom("cpu_throttled_pct", [[1, "0.10"], [2, "0.85"]])
    assert evidence.extract_cpu_throttled_pct(metrics)["value"] == 0.85


def _trace(trace_id, spans):
    return {
        "traceID": trace_id,
        "trace": {"batches": [{"resource": {}, "scopeSpans": [{"spans": spans}]}]},
    }


def test_p99_latency_delta_splits_baseline_and_incident_by_detection_time():
    traces = [
        # Baseline root span: 100ms, before detection.
        _trace(
            "t-baseline",
            [{"spanId": "a", "parentSpanId": "", "startTimeUnixNano": _ns(-300), "endTimeUnixNano": _ns(-299.9)}],
        ),
        # Incident root span: 400ms, after detection.
        _trace(
            "t-incident",
            [{"spanId": "b", "parentSpanId": "", "startTimeUnixNano": _ns(10), "endTimeUnixNano": _ns(10.4)}],
        ),
    ]
    feature = evidence.extract_p99_latency_delta(traces, DETECTED_AT)
    assert feature["value"] == 3.0  # 400ms vs 100ms baseline = +300%
    assert set(feature["evidence_refs"]) == {"tempo:t-baseline", "tempo:t-incident"}


def test_p99_latency_delta_ignores_non_root_spans():
    traces = [
        _trace(
            "t1",
            [{"spanId": "child", "parentSpanId": "parent", "startTimeUnixNano": _ns(1), "endTimeUnixNano": _ns(2)}],
        )
    ]
    feature = evidence.extract_p99_latency_delta(traces, DETECTED_AT)
    assert feature["value"] is None
    assert feature["evidence_refs"] == []


def test_error_rate_delta_counts_only_error_lines_and_splits_at_detection():
    logs = {
        "demo": {
            "data": {
                "result": [
                    {
                        "stream": {"pod": "payment-abc"},
                        "values": [
                            [_ns(-120), "INFO all good"],
                            [_ns(-60), "ERROR connection refused"],
                            [_ns(30), "ERROR connection refused"],
                            [_ns(45), "Traceback (most recent call last)"],
                        ],
                    }
                ]
            }
        }
    }
    feature = evidence.extract_error_rate_delta(logs, DETECTED_AT, WINDOW_START, WINDOW_END)
    assert feature["detail"]["baseline_errors"] == 1
    assert feature["detail"]["incident_errors"] == 2
    assert feature["evidence_refs"] == ["loki:demo"]
    # Same-ish absolute counts over a much shorter incident window means
    # a sharply higher rate, so the delta must be positive.
    assert feature["value"] > 0


def test_error_rate_delta_with_no_errors_is_none():
    logs = {"demo": {"data": {"result": [{"values": [[_ns(-10), "INFO fine"]]}]}}}
    feature = evidence.extract_error_rate_delta(logs, DETECTED_AT, WINDOW_START, WINDOW_END)
    assert feature["value"] is None
    assert feature["evidence_refs"] == []


def _deployment_row(row_id, images, replicas, offset_seconds):
    return {
        "id": row_id,
        "timestamp": DETECTED_AT + datetime.timedelta(seconds=offset_seconds),
        "resource_kind": "Deployment",
        "resource_name": "payment",
        "reason": None,
        "observed_state": {"images": images, "replicas_spec": replicas},
    }


def test_recent_deploy_diff_detects_image_change():
    rows = [
        _deployment_row(1, ["demo/payment:v1"], 1, -180),
        _deployment_row(2, ["demo/payment:v2"], 1, -30),
    ]
    feature = evidence.extract_recent_deploy_diff(rows, DETECTED_AT)
    assert feature["value"] is True
    assert feature["detail"]["changed"]["images"] == {
        "from": ["demo/payment:v1"],
        "to": ["demo/payment:v2"],
    }
    assert feature["evidence_refs"] == ["k8s_resource_event:1", "k8s_resource_event:2"]


def test_recent_deploy_diff_false_when_spec_unchanged():
    rows = [
        _deployment_row(1, ["demo/payment:v1"], 1, -180),
        _deployment_row(2, ["demo/payment:v1"], 1, -30),
    ]
    assert evidence.extract_recent_deploy_diff(rows, DETECTED_AT)["value"] is False


def test_dependency_error_correlation_only_flags_downstream_pods():
    rows = [
        _pod_row(1, "OOMKilled"),
        {**_pod_row(2, "CrashLoopBackOff"), "resource_name": "inventory-xyz"},
    ]
    feature = evidence.extract_dependency_error_correlation(rows, {"inventory-xyz"})
    assert feature["value"] is True
    assert feature["evidence_refs"] == ["k8s_resource_event:2"]

    assert evidence.extract_dependency_error_correlation(rows, set())["value"] is False


def test_build_evidence_summary_returns_all_features_with_refs():
    raw = RawEvidence(
        metrics={**_prom("memory_ratio", [[1, "0.97"]]), **_prom("cpu_throttled_pct", [[1, "0.02"]])},
        logs={},
        traces=[],
        k8s_resource_events=[_pod_row(1, "OOMKilled", restart_count=4)],
        topology={"pod": "payment-abc"},
    )
    summary = evidence.build_evidence_summary(raw, DETECTED_AT, WINDOW_START, WINDOW_END)

    assert set(summary) == {
        "oom_killed_count",
        "restart_delta",
        "memory_peak_ratio",
        "cpu_throttled_pct",
        "cpu_usage_ratio",
        "p99_latency_delta",
        "error_rate_delta",
        "recent_deploy_diff",
        "dependency_error_correlation",
    }
    assert summary["oom_killed_count"]["value"] == 1
    assert summary["memory_peak_ratio"]["value"] == 0.97
    assert all("evidence_refs" in feature for feature in summary.values())
