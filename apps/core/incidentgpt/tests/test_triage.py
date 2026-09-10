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
