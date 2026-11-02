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


def test_dependency_error_correlation_ignores_failures_from_before_the_incident():
    """A dependency that broke during an earlier experiment and has
    since recovered is still inside the ten-minute lookback. Without
    the time bound this fired True on a latency incident where nothing
    had errored at all, on OOM rows a previous trial left behind."""
    stale = {**_pod_row(1, "OOMKilled", offset_seconds=-400), "resource_name": "inventory-xyz"}
    fresh = {**_pod_row(2, "OOMKilled", offset_seconds=20), "resource_name": "inventory-xyz"}

    assert (
        evidence.extract_dependency_error_correlation([stale], {"inventory-xyz"}, DETECTED_AT)[
            "value"
        ]
        is False
    )
    assert (
        evidence.extract_dependency_error_correlation([fresh], {"inventory-xyz"}, DETECTED_AT)[
            "value"
        ]
        is True
    )


def test_dependency_error_correlation_ignores_event_rows():
    """Kubernetes re-emits Event objects on update with a current
    timestamp, so a long-resolved Event resurfaces looking fresh."""
    row = {
        **_pod_row(1, "Unhealthy", offset_seconds=20),
        "resource_kind": "Event",
        "resource_name": "inventory-xyz",
    }
    feature = evidence.extract_dependency_error_correlation(
        [row], {"inventory-xyz"}, DETECTED_AT
    )
    assert feature["value"] is False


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
        "log_excerpts",
        "recent_deploy_diff",
        "dependency_error_correlation",
        "downstream_latency_share",
        "downstream_error_origin",
        "container_start_failures",
        "deploy_symptom_lag_seconds",
    }
    assert summary["oom_killed_count"]["value"] == 1
    assert summary["memory_peak_ratio"]["value"] == 0.97
    assert all("evidence_refs" in feature for feature in summary.values())


# --- span-shape features (Phase 11) ---------------------------------


def _span(span_id, parent, start, end, error=False, kind=None):
    span = {
        "spanId": span_id,
        "parentSpanId": parent,
        "startTimeUnixNano": _ns(start),
        "endTimeUnixNano": _ns(end),
    }
    if error:
        span["status"] = {"code": 2}
    if kind is not None:
        span["kind"] = kind
    return span


def _service_trace(trace_id, by_service):
    """by_service: {service_name: [span, ...]} -> one Tempo trace entry."""
    return {
        "traceID": trace_id,
        "trace": {
            "batches": [
                {
                    "resource": {
                        "attributes": [
                            {"key": "service.name", "value": {"stringValue": service}}
                        ]
                    },
                    "scopeSpans": [{"spans": spans}],
                }
                for service, spans in by_service.items()
            ]
        },
    }


def _real_shape(trace_id, root_ms, call_ms, callee_ms=None):
    """The span tree OTel actually produces, verified against Tempo:

        checkout SERVER (root)
          checkout CLIENT   <- the caller's own outbound span
            payment SERVER  <- the callee, a *grandchild* of the root

    Tests written against an imagined root -> callee-span tree passed
    while the feature returned 0.0 on every real trace.
    """
    callee = [] if callee_ms is None else [_span("c", "b", 1.0, 1.0 + callee_ms / 1000)]
    return _service_trace(
        trace_id,
        {
            "checkout": [
                _span("a", None, 1, 1 + root_ms / 1000, kind="SPAN_KIND_SERVER"),
                _span("b", "a", 1.0, 1.0 + call_ms / 1000, kind="SPAN_KIND_CLIENT"),
            ],
            "payment": callee,
        },
    )


def test_downstream_latency_share_measures_time_spent_waiting():
    # 100ms at checkout, 90ms of it inside the call to payment.
    feature = evidence.extract_downstream_latency_share(
        [_real_shape("t1", root_ms=100, call_ms=90, callee_ms=5)], DETECTED_AT
    )
    assert 0.88 < feature["value"] < 0.92
    assert feature["evidence_refs"] == ["tempo:t1"]


def test_downstream_latency_share_is_low_when_the_caller_does_the_work():
    """The CPU-throttling shape: latency just as high, but spent
    locally, so it must not read as a network problem."""
    feature = evidence.extract_downstream_latency_share(
        [_real_shape("t2", root_ms=100, call_ms=5, callee_ms=4)], DETECTED_AT
    )
    assert feature["value"] < 0.10


def test_downstream_latency_share_ignores_the_services_own_internal_work():
    """An internal child is the service computing, not waiting."""
    trace = _service_trace(
        "t3",
        {
            "checkout": [
                _span("a", None, 1, 1.1, kind="SPAN_KIND_SERVER"),
                _span("b", "a", 1.0, 1.09, kind="SPAN_KIND_INTERNAL"),
            ]
        },
    )
    assert evidence.extract_downstream_latency_share([trace], DETECTED_AT)["value"] == 0.0


def test_downstream_latency_share_ignores_pre_incident_traces():
    trace = _service_trace(
        "t4",
        {
            "checkout": [
                _span("a", None, -300, -299.9, kind="SPAN_KIND_SERVER"),
                _span("b", "a", -300, -299.9, kind="SPAN_KIND_CLIENT"),
            ]
        },
    )
    feature = evidence.extract_downstream_latency_share([trace], DETECTED_AT)
    assert feature["value"] is None
    assert feature["evidence_refs"] == []


def test_downstream_error_origin_flags_errors_from_below():
    trace = _service_trace(
        "t5",
        {
            "checkout": [_span("a", None, 1, 1.1, error=True)],
            "payment": [_span("b", "a", 1.0, 1.09, error=True)],
        },
    )
    feature = evidence.extract_downstream_error_origin([trace], DETECTED_AT)
    assert feature["value"] == 1.0
    assert feature["detail"] == {"erroring_traces": 1, "downstream_origin": 1}


def test_downstream_error_origin_does_not_blame_a_dependency_for_local_errors():
    """The entry point errored and the dependency answered fine -- this
    is the service's own fault, and must not read as an outage."""
    trace = _service_trace(
        "t6",
        {
            "checkout": [_span("a", None, 1, 1.1, error=True)],
            "payment": [_span("b", "a", 1.0, 1.01)],
        },
    )
    assert evidence.extract_downstream_error_origin([trace], DETECTED_AT)["value"] == 0.0


def test_an_unreachable_dependency_still_counts_as_a_downstream_error():
    """The severe case, and the one that nearly slipped through: when a
    dependency is genuinely down it emits no span at all. Only the
    caller's failing client span survives, so attributing errors by
    span ownership alone would score a total outage 0.0 -- reading the
    worst failure as the caller's own bug."""
    trace = _service_trace(
        "t8",
        {
            "checkout": [
                _span("a", None, 1, 1.1, error=True, kind="SPAN_KIND_SERVER"),
                _span("b", "a", 1.0, 1.09, error=True, kind="SPAN_KIND_CLIENT"),
            ]
        },
    )
    assert evidence.extract_downstream_error_origin([trace], DETECTED_AT)["value"] == 1.0


def test_downstream_error_origin_is_none_when_nothing_errored():
    """No errors is no signal -- not evidence that dependencies are
    healthy, which would let a silent gap argue against an outage."""
    trace = _service_trace(
        "t7", {"checkout": [_span("a", None, 1, 1.1)], "payment": [_span("b", "a", 1.0, 1.09)]}
    )
    assert evidence.extract_downstream_error_origin([trace], DETECTED_AT)["value"] is None


# --- rollout features (Phase 11) ------------------------------------


def _waiting_pod_row(row_id, waiting_reason, offset_seconds=0):
    row = _pod_row(row_id, reason=waiting_reason, offset_seconds=offset_seconds)
    row["observed_state"]["container_statuses"][0]["waiting_reason"] = waiting_reason
    return row


def test_container_start_failures_counts_image_and_config_errors():
    rows = [
        _waiting_pod_row(1, "ImagePullBackOff"),
        _waiting_pod_row(2, "CreateContainerConfigError"),
        _pod_row(3, "OOMKilled"),
    ]
    feature = evidence.extract_container_start_failures(rows)
    assert feature["value"] == 2
    assert feature["detail"]["reasons"] == ["CreateContainerConfigError", "ImagePullBackOff"]
    assert "k8s_resource_event:3" not in feature["evidence_refs"]


def test_crashloopbackoff_is_not_counted_as_a_start_failure():
    """A container OOMKilled mid-run also backs off. Counting that here
    would hand every memory-exhaustion trial failed_deployment evidence."""
    rows = [_waiting_pod_row(1, "CrashLoopBackOff"), _pod_row(2, "OOMKilled")]
    assert evidence.extract_container_start_failures(rows)["value"] == 0


def test_deploy_symptom_lag_measures_from_the_spec_change():
    rows = [
        _deployment_row(1, ["payment:1.0"], 1, -600),
        _deployment_row(2, ["payment:bad"], 1, -60),
        _waiting_pod_row(3, "ImagePullBackOff", offset_seconds=-30),
    ]
    feature = evidence.extract_deploy_symptom_lag(rows, DETECTED_AT)
    assert feature["value"] == 30.0
    assert feature["detail"]["first_symptom_reason"] == "ImagePullBackOff"


def test_deploy_symptom_lag_is_negative_when_the_symptom_came_first():
    """Order is the whole point: a failure that predates the rollout
    cannot have been caused by it, however close the timestamps are."""
    rows = [
        _deployment_row(1, ["payment:1.0"], 1, -600),
        _pod_row(2, "OOMKilled", offset_seconds=-120),
        _deployment_row(3, ["payment:1.1"], 1, -60),
    ]
    assert evidence.extract_deploy_symptom_lag(rows, DETECTED_AT)["value"] == -60.0


def test_deploy_symptom_lag_is_none_without_a_spec_change():
    rows = [
        _deployment_row(1, ["payment:1.0"], 1, -600),
        _deployment_row(2, ["payment:1.0"], 1, -60),
        _pod_row(3, "OOMKilled", offset_seconds=-30),
    ]
    assert evidence.extract_deploy_symptom_lag(rows, DETECTED_AT)["value"] is None


def test_two_different_deployments_are_never_compared_with_each_other():
    """The regression that cost a memory-exhaustion diagnosis. With one
    prior-state row per workload in the list, comparing its first and
    last rows compared *checkout* against *payment* and reported
    'images changed from checkout:local to payment:local' -- two
    Deployments, neither of which had changed. failed_deployment scored
    0.65 on an OOM incident and beat memory_exhaustion."""
    rows = [
        {**_deployment_row(1, ["incidentgpt-demo/checkout:local"], 1, -600),
         "resource_name": "checkout"},
        {**_deployment_row(2, ["incidentgpt-demo/payment:local"], 1, -30),
         "resource_name": "payment"},
    ]
    assert evidence.extract_recent_deploy_diff(rows, DETECTED_AT)["value"] is False
    assert evidence.extract_deploy_symptom_lag(rows, DETECTED_AT)["value"] is None


def test_a_real_change_within_one_workload_is_still_detected():
    rows = [
        {**_deployment_row(1, ["incidentgpt-demo/checkout:local"], 1, -600),
         "resource_name": "checkout"},
        {**_deployment_row(2, ["incidentgpt-demo/payment:v1"], 1, -300),
         "resource_name": "payment"},
        {**_deployment_row(3, ["incidentgpt-demo/payment:v2"], 1, -30),
         "resource_name": "payment"},
    ]
    feature = evidence.extract_recent_deploy_diff(rows, DETECTED_AT)
    assert feature["value"] is True
    assert feature["detail"]["changed"]["images"] == {
        "from": ["incidentgpt-demo/payment:v1"],
        "to": ["incidentgpt-demo/payment:v2"],
    }


def test_scoping_to_a_workload_ignores_an_unrelated_rollout():
    """Another service rolling out during an incident is not evidence
    about this incident."""
    rows = [
        {**_deployment_row(1, ["incidentgpt-demo/checkout:v1"], 1, -600),
         "resource_name": "checkout"},
        {**_deployment_row(2, ["incidentgpt-demo/checkout:v2"], 1, -30),
         "resource_name": "checkout"},
    ]
    assert evidence.extract_recent_deploy_diff(rows, DETECTED_AT, "payment")["value"] is False
    assert evidence.extract_recent_deploy_diff(rows, DETECTED_AT, "checkout")["value"] is True


def test_a_benign_lifecycle_state_is_not_a_symptom():
    """`Unknown` and `ContainerCreating` share the reason field with real
    failures, and together with `Completed` they were the majority of
    reasons this cluster had recorded. A stray `Unknown` row 1.4s before
    a deliberately broken rollout became "the first symptom", made the
    lag negative, and silenced the signal meant to catch that rollout."""
    rows = [
        _deployment_row(1, ["demo/inventory:local"], 1, -600),
        {**_pod_row(2, "Unknown", offset_seconds=-62), "resource_name": "inventory-abc"},
        _deployment_row(3, ["demo/inventory:broken"], 1, -60),
        {**_pod_row(4, "ErrImagePull", offset_seconds=-30), "resource_name": "inventory-abc"},
    ]
    feature = evidence.extract_deploy_symptom_lag(rows, DETECTED_AT)
    assert feature["value"] == 30.0, "the rollout must precede the symptom"
    assert feature["detail"]["first_symptom_reason"] == "ErrImagePull"


def test_container_creating_on_a_dependency_is_not_a_dependency_outage():
    """Any non-null reason used to count, so a pod merely starting up
    read as the dependency failing."""
    benign = {**_pod_row(1, "ContainerCreating", offset_seconds=20), "resource_name": "inv-x"}
    failing = {**_pod_row(2, "OOMKilled", offset_seconds=20), "resource_name": "inv-x"}

    assert (
        evidence.extract_dependency_error_correlation([benign], {"inv-x"}, DETECTED_AT)["value"]
        is False
    )
    assert (
        evidence.extract_dependency_error_correlation([failing], {"inv-x"}, DETECTED_AT)["value"]
        is True
    )


def test_the_failure_reason_set_fails_closed_on_unknown_reasons():
    """An unrecognised reason is not a failure. Getting that backwards
    costs a correct diagnosis; missing a novel reason costs one
    signal's contribution."""
    assert "OOMKilled" in evidence.POD_FAILURE_REASONS
    assert "ImagePullBackOff" in evidence.POD_FAILURE_REASONS
    for benign in ("Unknown", "ContainerCreating", "Completed", "PodInitializing", "Running"):
        assert benign not in evidence.POD_FAILURE_REASONS, benign
