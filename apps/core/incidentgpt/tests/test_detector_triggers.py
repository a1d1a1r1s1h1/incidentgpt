"""Trigger normalization and pod resolution for service-level alerts.

Memory exhaustion announces itself on a specific pod. The failure
classes added in Phase 11 do not: a latency or error-rate alert is
computed over an aggregate, so the pod label is summed away before
Alertmanager ever sees it. These tests pin the two places that would
otherwise quietly drop those incidents on the floor.
"""
from types import SimpleNamespace

from incidentgpt.detector import scope, service


def _alert(**labels):
    return {"alerts": [{"status": "firing", "labels": labels}]}


def test_pod_level_alert_still_uses_the_pod_label():
    trigger = service.normalize_alertmanager_payload(
        _alert(
            namespace="demo",
            pod="payment-abc",
            alertname="DemoContainerMemoryNearLimit",
            failure_family="memory_exhaustion",
        )
    )[0]
    assert trigger.workload == "payment-abc"
    assert trigger.failure_family == "memory_exhaustion"


def test_service_level_alert_falls_back_to_the_job_label():
    """Without this the workload would be the alert *name*, so every
    latency incident in the cluster would fingerprint to the same
    thing regardless of which service was actually slow."""
    trigger = service.normalize_alertmanager_payload(
        _alert(
            namespace="demo",
            job="checkout",
            alertname="DemoHighRequestLatency",
            failure_family="latency_degradation",
        )
    )[0]
    assert trigger.workload == "checkout"


def test_resolved_alerts_are_not_triggers():
    payload = {
        "alerts": [{"status": "resolved", "labels": {"namespace": "demo", "job": "checkout"}}]
    }
    assert service.normalize_alertmanager_payload(payload) == []


# --- pod resolution -------------------------------------------------


class _FakeV1:
    def __init__(self, existing_pod=None, listed=()):
        self.existing_pod = existing_pod
        self.listed = list(listed)
        self.list_calls = []

    def read_namespaced_pod(self, name, namespace):
        if name != self.existing_pod:
            raise RuntimeError("404")
        return SimpleNamespace(metadata=SimpleNamespace(name=name))

    def list_namespaced_pod(self, namespace, label_selector):
        self.list_calls.append(label_selector)
        return SimpleNamespace(items=self.listed)


def _pod(name, phase="Running"):
    return SimpleNamespace(
        metadata=SimpleNamespace(name=name), status=SimpleNamespace(phase=phase)
    )


def test_a_workload_that_is_already_a_pod_is_returned_unchanged():
    v1 = _FakeV1(existing_pod="payment-abc")
    assert scope.resolve_pod_name(v1, "demo", "payment-abc") == "payment-abc"
    assert v1.list_calls == []


def test_a_service_name_resolves_to_one_of_its_pods():
    v1 = _FakeV1(listed=[_pod("checkout-1")])
    assert scope.resolve_pod_name(v1, "demo", "checkout") == "checkout-1"
    assert v1.list_calls == ["app=checkout"]


def test_a_terminating_replica_is_not_chosen_over_a_running_one():
    """Resolving onto a pod on its way out would walk topology from
    something about to disappear."""
    v1 = _FakeV1(listed=[_pod("checkout-old", phase="Succeeded"), _pod("checkout-new")])
    assert scope.resolve_pod_name(v1, "demo", "checkout") == "checkout-new"


def test_resolution_failure_returns_the_workload_rather_than_raising():
    """Scope computation already tolerates a pod that has vanished, so
    this must surface as that same expected failure -- not a new one
    thrown from inside the resolver."""

    class _Broken(_FakeV1):
        def list_namespaced_pod(self, namespace, label_selector):
            raise RuntimeError("api down")

    assert scope.resolve_pod_name(_Broken(), "demo", "checkout") == "checkout"
    assert scope.resolve_pod_name(_FakeV1(listed=[]), "demo", "checkout") == "checkout"
