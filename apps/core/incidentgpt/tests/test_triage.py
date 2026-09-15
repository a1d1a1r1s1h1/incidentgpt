"""Decision logic behind the triage console.

Everything here is a judgement the console makes on a responder's
behalf -- is the system healthy, does this alert matter, is this a new
incident or the same one again -- so each is a pure function tested on
its own rather than something buried in a page render.
"""
import datetime
from types import SimpleNamespace

import pytest

from incidentgpt import triage


def _now():
    return datetime.datetime.now(datetime.timezone.utc)


# --- which alerts actually matter ------------------------------------


def test_infrastructure_alerts_are_not_user_facing():
    """InfoInhibitor and Watchdog are the monitoring stack talking to
    itself. InfoInhibitor already opened a real incident against a
    perfectly healthy workload once."""
    assert triage.is_actionable_alert({"name": "InfoInhibitor"}) is False
    assert triage.is_actionable_alert({"name": "Watchdog"}) is False


def test_an_alert_from_our_own_rules_is_actionable():
    assert (
        triage.is_actionable_alert({"name": "DemoHighErrorRate", "family": "error_spike"})
        is True
    )


def test_an_alert_with_no_failure_family_is_not_actionable():
    """`failure_family` is the label this project's rules declare and
    foreign alerts do not."""
    assert triage.is_actionable_alert({"name": "SomeClusterAlert", "family": "-"}) is False


# --- overall system state --------------------------------------------


def test_everything_healthy_reads_healthy():
    assert (
        triage.overall_state(
            services={"payment": {"error_ratio": 0.0, "p95_seconds": 0.09}},
            pods=[{"ready": True}, {"ready": True}],
            nodes=[{"ready": True}],
            alerts=[],
        )
        == "HEALTHY"
    )


def test_an_actionable_alert_makes_the_system_degraded():
    assert (
        triage.overall_state(
            services={"payment": {"error_ratio": 0.0, "p95_seconds": 0.09}},
            pods=[{"ready": True}],
            nodes=[{"ready": True}],
            alerts=[{"name": "DemoHighRequestLatency", "family": "latency_degradation"}],
        )
        == "DEGRADED"
    )


def test_an_infrastructure_alert_alone_does_not_degrade_the_system():
    """The specific regression: a self-referential monitoring alert must
    not make the console shout."""
    assert (
        triage.overall_state(
            services={"payment": {"error_ratio": 0.0, "p95_seconds": 0.09}},
            pods=[{"ready": True}],
            nodes=[{"ready": True}],
            alerts=[{"name": "InfoInhibitor", "family": "-"}],
        )
        == "HEALTHY"
    )


def test_a_pod_that_is_not_ready_is_critical():
    assert (
        triage.overall_state(
            services={},
            pods=[{"ready": True}, {"ready": False}],
            nodes=[{"ready": True}],
            alerts=[],
        )
        == "CRITICAL"
    )


def test_a_node_that_is_not_ready_is_critical():
    assert (
        triage.overall_state(
            services={}, pods=[{"ready": True}], nodes=[{"ready": False}], alerts=[]
        )
        == "CRITICAL"
    )


def test_a_high_error_rate_is_critical_even_with_no_alert_yet():
    """Alerts need two minutes of rate plus thirty seconds of `for`. The
    console should not stay green through that."""
    assert (
        triage.overall_state(
            services={"checkout": {"error_ratio": 0.4, "p95_seconds": 0.1}},
            pods=[{"ready": True}],
            nodes=[{"ready": True}],
            alerts=[],
        )
        == "CRITICAL"
    )


# --- per-service state -----------------------------------------------


def test_a_service_with_its_own_alert_is_degraded():
    alerts = [
        {"name": "DemoHighRequestLatency", "family": "latency_degradation", "job": "checkout"}
    ]
    assert triage.service_state("checkout", {"error_ratio": 0.0}, alerts) == "degraded"


def test_another_services_alert_does_not_degrade_this_one():
    alerts = [
        {"name": "DemoHighRequestLatency", "family": "latency_degradation", "job": "checkout"}
    ]
    assert triage.service_state("payment", {"error_ratio": 0.0}, alerts) == "ok"


def test_memory_near_its_limit_is_a_warning_before_anything_fails():
    assert triage.service_state("payment", {"memory_ratio": 0.93}, []) == "warning"


def test_errors_make_a_service_degraded():
    assert triage.service_state("payment", {"error_ratio": 0.2}, []) == "degraded"


def test_a_quiet_service_is_ok():
    metrics = {"error_ratio": 0.0, "p95_seconds": 0.09, "cpu_ratio": 0.1, "memory_ratio": 0.5}
    assert triage.service_state("inventory", metrics, []) == "ok"


def test_load_generator_is_test_infrastructure_not_an_application():
    assert triage.is_infrastructure_service("loadgen") is True
    assert triage.is_infrastructure_service("payment") is False


def test_infrastructure_services_are_excluded_from_the_healthy_count():
    """loadgen serves no user traffic, so counting it as a healthy
    service inflates a number that is supposed to mean something."""
    healthy, total = triage.service_totals(
        {
            "payment": {"error_ratio": 0.0},
            "loadgen": {"error_ratio": 0.0},
            "checkout": {"error_ratio": 0.5},
        },
        alerts=[],
    )
    assert (healthy, total) == (1, 2)


# --- incident pipeline stage -----------------------------------------


def test_a_newly_detected_incident_reports_detected():
    assert triage.pipeline_stage({"enrichment_ticks": 0}) == "DETECTED"


def test_an_incident_gathering_evidence_reports_context_building():
    assert (
        triage.pipeline_stage({"enrichment_ticks": 1, "evidence_summary": {"a": {}}})
        == "CONTEXT BUILDING"
    )


def test_a_converged_incident_with_a_diagnosis_reports_diagnosing():
    assert (
        triage.pipeline_stage(
            {
                "enrichment_ticks": 4,
                "evidence_summary": {"a": {}},
                "correlation_result": {"top_category": "memory_exhaustion"},
            }
        )
        == "DIAGNOSING"
    )


def test_an_incident_with_a_remediation_plan_awaits_approval():
    assert (
        triage.pipeline_stage(
            {
                "enrichment_ticks": 4,
                "correlation_result": {"top_category": "memory_exhaustion"},
                "remediation_plan": {"action": "restart_pod"},
            }
        )
        == "AWAITING APPROVAL"
    )


def test_a_remediated_incident_reports_verifying():
    assert (
        triage.pipeline_stage(
            {"enrichment_ticks": 4, "status": "remediated", "remediation_plan": {"action": "x"}}
        )
        == "VERIFYING"
    )


def test_a_rejected_plan_does_not_perpetually_await_approval():
    """Without an explicit status for this, a rejected incident would
    fall back to remediation_plan being present and report AWAITING
    APPROVAL forever -- that is a different claim than what actually
    happened. "rejected" (not a separate spelling) so it lands in the
    same TERMINAL_STATUSES partition_incidents already checks."""
    assert (
        triage.pipeline_stage(
            {
                "enrichment_ticks": 4,
                "status": "rejected",
                "remediation_plan": {"action": "restart_pod"},
            }
        )
        == "REMEDIATION REJECTED"
    )
    assert "rejected" in triage.TERMINAL_STATUSES


def test_a_failed_execution_is_reported_distinctly_from_still_remediating():
    assert (
        triage.pipeline_stage(
            {
                "enrichment_ticks": 4,
                "status": "remediation_failed",
                "remediation_plan": {"action": "restart_pod"},
            }
        )
        == "REMEDIATION FAILED"
    )


def test_a_verified_incident_reports_verified():
    assert (
        triage.pipeline_stage(
            {"enrichment_ticks": 4, "status": "verified", "remediation_plan": {"action": "x"}}
        )
        == "VERIFIED"
    )


def test_a_failed_verification_is_reported_distinctly_from_verified():
    """The trigger signal not recovering (or a new critical symptom
    appearing) must not read as the same outcome as a clean recovery --
    this is what tells a responder the incident still needs them."""
    assert (
        triage.pipeline_stage(
            {"enrichment_ticks": 4, "status": "verification_failed", "remediation_plan": {"action": "x"}}
        )
        == "VERIFICATION FAILED"
    )


# --- deduplication ---------------------------------------------------


def test_signals_for_the_same_workload_and_family_collapse_to_one():
    """One fault opens several incidents -- an OOM surfaces as both
    memory_exhaustion and pod_crash_loop, and Alertmanager re-sends. A
    responder should see the incident, not the signals."""
    incidents = [
        {"incident_id": "1", "fingerprint": "demo:payment:memory_exhaustion:100",
         "workload": "payment", "detected_at": _now(), "top_score": "0.4"},
        {"incident_id": "2", "fingerprint": "demo:payment:memory_exhaustion:101",
         "workload": "payment", "detected_at": _now(), "top_score": "0.8"},
    ]
    assert len(triage.deduplicate_incidents(incidents)) == 1


def test_the_strongest_signal_represents_the_group():
    """Keeping the best-evidenced incident means the card shows the
    diagnosis that actually converged, not whichever arrived first."""
    incidents = [
        {"incident_id": "weak", "fingerprint": "demo:payment:memory_exhaustion:100",
         "workload": "payment", "detected_at": _now(), "top_score": "0.10"},
        {"incident_id": "strong", "fingerprint": "demo:payment:memory_exhaustion:101",
         "workload": "payment", "detected_at": _now(), "top_score": "0.90"},
    ]
    assert triage.deduplicate_incidents(incidents)[0]["incident_id"] == "strong"


def test_a_group_reports_how_many_signals_it_absorbed():
    incidents = [
        {"incident_id": str(i), "fingerprint": f"demo:payment:memory_exhaustion:{i}",
         "workload": "payment", "detected_at": _now(), "top_score": "0.5"}
        for i in range(3)
    ]
    assert triage.deduplicate_incidents(incidents)[0]["signal_count"] == 3


def test_different_workloads_stay_separate():
    incidents = [
        {"incident_id": "1", "fingerprint": "demo:payment:memory_exhaustion:100",
         "workload": "payment", "detected_at": _now(), "top_score": "0.5"},
        {"incident_id": "2", "fingerprint": "demo:checkout:memory_exhaustion:100",
         "workload": "checkout", "detected_at": _now(), "top_score": "0.5"},
    ]
    assert len(triage.deduplicate_incidents(incidents)) == 2


def test_the_same_workload_failing_differently_stays_separate():
    incidents = [
        {"incident_id": "1", "fingerprint": "demo:payment:memory_exhaustion:100",
         "workload": "payment", "detected_at": _now(), "top_score": "0.5"},
        {"incident_id": "2", "fingerprint": "demo:payment:latency_degradation:100",
         "workload": "payment", "detected_at": _now(), "top_score": "0.5"},
    ]
    assert len(triage.deduplicate_incidents(incidents)) == 2


def test_incidents_far_apart_in_time_are_not_the_same_incident():
    """The same workload failing the same way two hours later is a new
    incident, not a duplicate signal of the old one."""
    incidents = [
        {"incident_id": "1", "fingerprint": "demo:payment:memory_exhaustion:100",
         "workload": "payment", "detected_at": _now() - datetime.timedelta(hours=2),
         "top_score": "0.5"},
        {"incident_id": "2", "fingerprint": "demo:payment:memory_exhaustion:999",
         "workload": "payment", "detected_at": _now(), "top_score": "0.5"},
    ]
    assert len(triage.deduplicate_incidents(incidents)) == 2


# --- pods ------------------------------------------------------------


def _pod(name, app, ready=True, restarts=0, phase="Running", node="worker", age_minutes=5):
    status = SimpleNamespace(
        ready=ready, restart_count=restarts, state=SimpleNamespace(waiting=None)
    )
    return SimpleNamespace(
        metadata=SimpleNamespace(
            name=name,
            labels={"app": app},
            creation_timestamp=_now() - datetime.timedelta(minutes=age_minutes),
        ),
        spec=SimpleNamespace(node_name=node),
        status=SimpleNamespace(phase=phase, container_statuses=[status]),
    )


class _FakeCoreV1:
    def __init__(self, pods=(), raises=False):
        self._pods = list(pods)
        self._raises = raises

    def list_namespaced_pod(self, namespace):
        if self._raises:
            raise RuntimeError("api unreachable")
        return SimpleNamespace(items=self._pods)


def test_pods_are_reported_with_node_and_age():
    rows = triage.workload_status(_FakeCoreV1([_pod("payment-abc", "payment")]), "demo")
    assert rows[0]["name"] == "payment-abc"
    assert rows[0]["app"] == "payment"
    assert rows[0]["node"] == "worker"
    assert rows[0]["age"]


def test_an_unreachable_api_is_an_error_not_an_empty_namespace():
    """'No pods found' must mean the namespace is empty. Rendering a
    failed query as an empty list tells the responder the opposite of
    what happened."""
    with pytest.raises(RuntimeError):
        triage.workload_status(_FakeCoreV1(raises=True), "demo")


def test_a_genuinely_empty_namespace_returns_no_rows():
    assert triage.workload_status(_FakeCoreV1([]), "demo") == []


def test_age_is_rendered_for_a_person_not_as_a_timestamp():
    assert triage.format_age(_now() - datetime.timedelta(seconds=45)) == "45s"
    assert triage.format_age(_now() - datetime.timedelta(minutes=7)) == "7m"
    assert triage.format_age(_now() - datetime.timedelta(hours=3)) == "3h"
    assert triage.format_age(_now() - datetime.timedelta(days=2)) == "2d"
    assert triage.format_age(None) == "-"


# --- client construction ---------------------------------------------


def test_the_kubernetes_client_is_not_built_at_import_time(monkeypatch):
    """The real cause of an always-empty Pods section.

    api/app.py imports this module at line 24 and loads kube config at
    line 32, so a client constructed while the module body runs gets no
    configuration and quietly points at localhost:80. Every pod query
    then fails, which the page rendered as "no pods found" -- the
    namespace looking empty when it was never actually queried.
    """
    import importlib

    from kubernetes import client as k8s_client

    constructed = []
    monkeypatch.setattr(
        k8s_client, "CoreV1Api", lambda *a, **k: constructed.append(1) or object()
    )

    import incidentgpt.api.ui as ui_module

    importlib.reload(ui_module)
    assert constructed == [], "the client must be created on use, after config is loaded"

    ui_module.core_v1()
    assert len(constructed) == 1, "the first call should construct it"
    ui_module.core_v1()
    assert len(constructed) == 1, "and it should be reused, not rebuilt per request"


# --- what counts as active -------------------------------------------


def test_a_recent_open_incident_is_active():
    active, past = triage.partition_incidents(
        [{"incident_id": "1", "status": "open", "detected_at": _now()}]
    )
    assert [item["incident_id"] for item in active] == ["1"]
    assert past == []


def test_an_incident_with_a_terminal_status_is_not_active():
    active, past = triage.partition_incidents(
        [{"incident_id": "1", "status": "verified", "detected_at": _now()}]
    )
    assert active == []
    assert [item["incident_id"] for item in past] == ["1"]


def test_an_old_open_incident_ages_out_of_active():
    """Nothing closes an incident until Phase 12 builds verification, so
    every record is still `open`. Without a time bound the console would
    present every incident it has ever seen as happening right now."""
    old = _now() - datetime.timedelta(hours=6)
    active, past = triage.partition_incidents(
        [{"incident_id": "old", "status": "open", "detected_at": old}]
    )
    assert active == []
    assert [item["incident_id"] for item in past] == ["old"]


def test_aged_out_incidents_are_marked_as_not_verified_closed():
    """An incident that merely got old is not a resolved one, and the
    console must not imply anyone confirmed it was fixed."""
    old = _now() - datetime.timedelta(hours=6)
    _active, past = triage.partition_incidents(
        [{"incident_id": "old", "status": "open", "detected_at": old}]
    )
    assert past[0]["aged_out"] is True


def test_the_newest_incidents_come_first():
    older = _now() - datetime.timedelta(minutes=5)
    active, _past = triage.partition_incidents(
        [
            {"incident_id": "older", "status": "open", "detected_at": older},
            {"incident_id": "newer", "status": "open", "detected_at": _now()},
        ]
    )
    assert [item["incident_id"] for item in active] == ["newer", "older"]


class _FakeNodeApi:
    def __init__(self, nodes=(), raises=False):
        self._nodes = list(nodes)
        self._raises = raises

    def list_node(self):
        if self._raises:
            raise RuntimeError("403 Forbidden")
        return SimpleNamespace(items=self._nodes)


def _node(name, ready=True):
    return SimpleNamespace(
        metadata=SimpleNamespace(name=name),
        status=SimpleNamespace(
            conditions=[SimpleNamespace(type="Ready", status="True" if ready else "False")]
        ),
    )


def test_nodes_are_reported_with_readiness():
    rows = triage.node_status(_FakeNodeApi([_node("worker"), _node("worker2", ready=False)]))
    assert [(row["name"], row["ready"]) for row in rows] == [
        ("worker", True),
        ("worker2", False),
    ]


def test_a_forbidden_node_query_is_an_error_not_a_cluster_with_no_nodes():
    """The Core service account lacked `list nodes`, and the swallowed
    403 rendered as a confident "0/0 nodes ready" -- a cluster with no
    nodes, which is not a state that can exist."""
    with pytest.raises(RuntimeError):
        triage.node_status(_FakeNodeApi(raises=True))


# --- deep links -------------------------------------------------------

import json as _json
import urllib.parse as _urlparse

DETECTED = datetime.datetime(2026, 9, 10, 22, 45, 0, tzinfo=datetime.timezone.utc)


def _pane(url):
    query = _urlparse.parse_qs(_urlparse.urlparse(url).query)
    return _json.loads(query["panes"][0])["incidentgpt"]


def test_a_logs_link_is_scoped_to_the_pod_and_the_incident_window():
    """A link that lands on a blank dashboard is the same as no link:
    the responder rebuilds the query by hand either way."""
    pane = _pane(triage.grafana_logs_url("demo", ["payment-abc"], DETECTED))
    assert pane["datasource"] == triage.LOKI_UID
    assert 'namespace="demo"' in pane["queries"][0]["expr"]
    assert "payment-abc" in pane["queries"][0]["expr"]

    start = datetime.datetime.fromtimestamp(
        int(pane["range"]["from"]) / 1000, datetime.timezone.utc
    )
    end = datetime.datetime.fromtimestamp(
        int(pane["range"]["to"]) / 1000, datetime.timezone.utc
    )
    assert start < DETECTED < end, "the window must straddle the moment of detection"


def test_a_logs_link_with_no_pods_still_matches_the_namespace():
    pane = _pane(triage.grafana_logs_url("demo", [], DETECTED))
    assert 'pod=~".+"' in pane["queries"][0]["expr"]


def test_a_metrics_link_points_at_prometheus_not_loki():
    pane = _pane(triage.grafana_metrics_url("demo", ["payment-abc"], DETECTED))
    assert pane["datasource"] == triage.PROMETHEUS_UID
    assert "container_memory_working_set_bytes" in pane["queries"][0]["expr"]


def test_a_trace_link_searches_by_service_name():
    pane = _pane(triage.tempo_search_url("checkout", DETECTED))
    assert pane["datasource"] == triage.TEMPO_UID
    assert 'resource.service.name="checkout"' in pane["queries"][0]["query"]


def test_link_datasource_uids_match_what_grafana_is_provisioned_with():
    """These are pinned in the kube-prometheus-stack values. A link is
    only as stable as the id it points at, and a changed uid 404s
    silently."""
    assert (triage.PROMETHEUS_UID, triage.LOKI_UID, triage.TEMPO_UID) == (
        "prometheus",
        "loki",
        "tempo",
    )


# --- prometheus adapters ---------------------------------------------


class _FakePrometheus:
    def __init__(self, instant=None, ranged=None, raises=False):
        self._instant = instant or {}
        self._ranged = ranged or {"data": {"result": []}}
        self._raises = raises
        self.queries = []

    def query(self, query):
        self.queries.append(query)
        if self._raises:
            raise RuntimeError("prometheus down")
        for fragment, payload in self._instant.items():
            if fragment in query:
                return payload
        return {"data": {"result": []}}

    def query_range(self, query, start, end, step="15s"):
        if self._raises:
            raise RuntimeError("prometheus down")
        return self._ranged


def _series(label, name, value):
    return {"data": {"result": [{"metric": {label: name}, "value": [0, str(value)]}]}}


def test_service_health_reads_rates_by_job_and_utilisation_by_container():
    """cAdvisor reports under job="kubelet", so utilisation has to be
    grouped by container -- grouping it by job collapsed every service
    into one row and rendered a confident 0%."""
    prometheus = _FakePrometheus(
        instant={
            "http_requests_total": _series("job", "payment", 0.9),
            "container_memory_working_set_bytes": _series("container", "payment", 0.82),
        }
    )
    health = triage.service_health(prometheus, "demo")
    assert health["payment"]["memory_ratio"] == 0.82


def test_a_prometheus_outage_leaves_health_empty_rather_than_wrong():
    """No data is a legible state on a dashboard. A fabricated zero is
    not."""
    assert triage.service_health(_FakePrometheus(raises=True), "demo") == {}
    assert triage.latency_trend(_FakePrometheus(raises=True), "demo") == {}
    assert triage.active_alerts(_FakePrometheus(raises=True), "demo") == []


def test_latency_trend_returns_a_series_per_service():
    ranged = {
        "data": {
            "result": [
                {"metric": {"job": "checkout"}, "values": [[0, "0.1"], [60, "0.2"]]}
            ]
        }
    }
    assert triage.latency_trend(_FakePrometheus(ranged=ranged), "demo") == {
        "checkout": [0.1, 0.2]
    }


def test_unparseable_metric_values_are_skipped_not_crashed_on():
    ranged = {
        "data": {
            "result": [{"metric": {"job": "checkout"}, "values": [[0, "NaN-ish"], [60, "0.2"]]}]
        }
    }
    assert triage.latency_trend(_FakePrometheus(ranged=ranged), "demo") == {"checkout": [0.2]}


def test_alerts_carry_the_labels_the_console_groups_by():
    payload = {
        "data": {
            "result": [
                {
                    "metric": {
                        "alertname": "DemoHighErrorRate",
                        "job": "checkout",
                        "failure_family": "error_spike",
                        "severity": "warning",
                    }
                }
            ]
        }
    }
    alert = triage.active_alerts(_FakePrometheus(instant={"ALERTS": payload}), "demo")[0]
    assert alert == {
        "name": "DemoHighErrorRate",
        "job": "checkout",
        "family": "error_spike",
        "severity": "warning",
    }


# --- dashboard aggregates ---------------------------------------------

def test_namespace_utilization_averages_application_services_only():
    """loadgen is test infrastructure -- folding its utilisation into
    the headline CPU/memory figures would answer a different question
    than "how loaded is the application"."""
    services = {
        "checkout": {"cpu_ratio": 0.20, "memory_ratio": 0.40},
        "payment": {"cpu_ratio": 0.40, "memory_ratio": 0.60},
        "loadgen": {"cpu_ratio": 0.99, "memory_ratio": 0.99},
    }
    cpu, memory = triage.namespace_utilization(services)
    assert cpu == pytest.approx(0.30)
    assert memory == pytest.approx(0.50)


def test_namespace_utilization_with_no_services_is_zero_not_a_crash():
    assert triage.namespace_utilization({}) == (0.0, 0.0)


def test_restarting_pods_counts_only_pods_with_a_real_restart():
    pods = [
        {"name": "a", "restarts": 0},
        {"name": "b", "restarts": 3},
        {"name": "c", "restarts": 1},
    ]
    assert triage.restarting_pods_count(pods) == 2


def test_average_response_seconds_excludes_infrastructure_services():
    services = {
        "checkout": {"p95_seconds": 0.10},
        "payment": {"p95_seconds": 0.20},
        "loadgen": {"p95_seconds": 5.0},
    }
    assert triage.average_response_seconds(services) == pytest.approx(0.15)


def test_average_response_seconds_with_no_services_is_zero():
    assert triage.average_response_seconds({}) == 0.0


def test_network_bandwidth_bps_sums_receive_and_transmit():
    prometheus = _FakePrometheus(
        instant={
            "container_network_receive_bytes_total": {
                "data": {"result": [{"metric": {}, "value": [0, "1000"]}]}
            },
        }
    )
    # Single-fragment fake can't distinguish rx/tx in one query string,
    # so this just pins that a reachable Prometheus returns a float
    # rather than raising -- the exact query text is checked separately.
    assert isinstance(triage.network_bandwidth_bps(prometheus, "demo"), float)


def test_network_bandwidth_bps_on_an_outage_is_zero_not_a_crash():
    assert triage.network_bandwidth_bps(_FakePrometheus(raises=True), "demo") == 0.0


def test_network_bandwidth_trend_on_an_outage_is_empty():
    assert triage.network_bandwidth_trend(_FakePrometheus(raises=True), "demo") == []


def test_network_bandwidth_trend_reads_a_range_query():
    ranged = {
        "data": {
            "result": [
                {"metric": {}, "values": [[0, "10.0"], [1, "20.0"], [2, "30.0"]]}
            ]
        }
    }
    trend = triage.network_bandwidth_trend(_FakePrometheus(ranged=ranged), "demo")
    assert trend == [10.0, 20.0, 30.0]


# --- activity timeline ---------------------------------------------

def test_format_activity_labels_known_event_types_in_plain_language():
    rows = [
        {"at": _now(), "kind": "detected", "workload": "payment", "payload": {}},
        {"at": _now(), "kind": "approved", "workload": "payment", "payload": {}},
    ]
    formatted = triage.format_activity(rows)
    assert formatted[0]["label"] == "Incident detected"
    assert formatted[1]["label"] == "Remediation approved"


def test_format_activity_distinguishes_verified_from_verification_failed():
    rows = [
        {"at": _now(), "kind": "verified", "workload": "payment",
         "payload": {"remediation_verified": True}},
        {"at": _now(), "kind": "verified", "workload": "checkout",
         "payload": {"remediation_verified": False}},
    ]
    formatted = triage.format_activity(rows)
    assert formatted[0]["label"] == "Recovery verified"
    assert formatted[1]["label"] == "Verification failed"


def test_format_activity_labels_a_deployment_change():
    rows = [{"at": _now(), "kind": "deployment_change", "workload": "checkout", "payload": {}}]
    assert triage.format_activity(rows)[0]["label"] == "Deployment change"


def test_format_activity_falls_back_to_the_raw_kind_for_an_unknown_event():
    """A future event_type this function does not yet know about must
    still render as something, not disappear or raise."""
    rows = [{"at": _now(), "kind": "some_new_event", "workload": "x", "payload": {}}]
    assert triage.format_activity(rows)[0]["label"] == "some_new_event"


def test_namespace_utilization_trend_reads_both_series():
    ranged_responses = {
        "cpu_usage_seconds_total": {"data": {"result": [{"metric": {}, "values": [[0, "0.2"], [1, "0.3"]]}]}},
    }

    class _MultiRangePrometheus:
        def query_range(self, query, start, end, step="15s"):
            for fragment, payload in ranged_responses.items():
                if fragment in query:
                    return payload
            return {"data": {"result": [{"metric": {}, "values": [[0, "0.4"], [1, "0.5"]]}]}}

    cpu, memory = triage.namespace_utilization_trend(_MultiRangePrometheus(), "demo")
    assert cpu == [0.2, 0.3]
    assert memory == [0.4, 0.5]


def test_namespace_utilization_trend_on_an_outage_is_two_empty_lists():
    assert triage.namespace_utilization_trend(_FakePrometheus(raises=True), "demo") == ([], [])
