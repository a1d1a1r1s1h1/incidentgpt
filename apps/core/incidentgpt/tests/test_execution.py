"""Specifies the Execution Service: applies an approved remediation
plan via the typed Kubernetes API client, never by shelling out.

Every action does a server-side dry-run first and only proceeds to the
real call if that succeeds -- the design spec's final Policy Engine
pipeline stage, performed here because it needs a live connection to
the specific target object that the Policy Engine itself deliberately
does not hold. A dry-run failure denies the same way every other gate
in this project fails closed: an explicit `applied: False` and a
recorded reason, never an exception the caller has to remember to
catch, and never a result indistinguishable from success.

Fakes stand in for the Kubernetes client rather than mocks, matching
this project's existing test style (plain objects, not unittest.mock)
and reusing the K8s client's own `.to_dict()` convention so the same
code path handles both a fake object in tests and a real one against
a cluster.
"""
from __future__ import annotations

from kubernetes.client.rest import ApiException

from incidentgpt.remediation import execution


class _CallLog:
    def __init__(self):
        self.calls = []

    def record(self, call_name, **kwargs):
        self.calls.append((call_name, kwargs))


class _Template:
    def __init__(self, image):
        self.image = image

    def to_dict(self):
        return {"spec": {"containers": [{"image": self.image}]}}


class _ReplicaSetSpec:
    def __init__(self, image):
        self.template = _Template(image)


class _ReplicaSet:
    def __init__(self, name, revision, image):
        self.metadata = type(
            "M", (), {"name": name, "annotations": {"deployment.kubernetes.io/revision": revision}}
        )()
        self.spec = _ReplicaSetSpec(image)


class FakeAppsV1:
    """Enough of AppsV1Api to exercise scale_replicas and
    rollback_deployment without a cluster."""

    def __init__(self, replicasets=None, dry_run_fails=False, patch_fails=False):
        self.log = _CallLog()
        self._replicasets = replicasets or []
        self.dry_run_fails = dry_run_fails
        self.patch_fails = patch_fails

    def list_namespaced_replica_set(self, namespace, label_selector=None):
        self.log.record("list_namespaced_replica_set", namespace=namespace)
        return type("L", (), {"items": self._replicasets})()

    def patch_namespaced_deployment(self, name, namespace, body, dry_run=None):
        self.log.record("patch_namespaced_deployment", name=name, body=body, dry_run=dry_run)
        if dry_run and self.dry_run_fails:
            raise ApiException(status=422, reason="dry run rejected")
        if not dry_run and self.patch_fails:
            raise ApiException(status=500, reason="patch failed")
        return {}

    def patch_namespaced_deployment_scale(self, name, namespace, body, dry_run=None):
        self.log.record(
            "patch_namespaced_deployment_scale", name=name, body=body, dry_run=dry_run
        )
        if dry_run and self.dry_run_fails:
            raise ApiException(status=422, reason="dry run rejected")
        if not dry_run and self.patch_fails:
            raise ApiException(status=500, reason="patch failed")
        return {}


class FakeCoreV1:
    def __init__(self, dry_run_fails=False, delete_fails=False):
        self.log = _CallLog()
        self.dry_run_fails = dry_run_fails
        self.delete_fails = delete_fails

    def delete_namespaced_pod(self, name, namespace, dry_run=None):
        self.log.record("delete_namespaced_pod", name=name, dry_run=dry_run)
        if dry_run and self.dry_run_fails:
            raise ApiException(status=422, reason="dry run rejected")
        if not dry_run and self.delete_fails:
            raise ApiException(status=500, reason="delete failed")
        return {}


def _plan(action, target="checkout", parameters=None):
    return {"action": action, "target": target, "parameters": parameters or {}}


# --- restart_pod -----------------------------------------------------

def test_restart_pod_dry_runs_before_the_real_delete():
    core_v1 = FakeCoreV1()
    result = execution.apply_action(None, core_v1, "demo", _plan("restart_pod"))
    assert result["applied"] is True
    assert [name for name, _ in core_v1.log.calls] == [
        "delete_namespaced_pod",
        "delete_namespaced_pod",
    ]
    dry_run_call, real_call = core_v1.log.calls
    assert dry_run_call[1]["dry_run"] == ["All"]
    assert real_call[1]["dry_run"] is None


def test_restart_pod_is_not_applied_when_the_dry_run_fails():
    core_v1 = FakeCoreV1(dry_run_fails=True)
    result = execution.apply_action(None, core_v1, "demo", _plan("restart_pod"))
    assert result["applied"] is False
    assert result["dry_run_ok"] is False
    assert result["error"]
    # The dry run failing must stop the real call, not merely be noted
    # alongside it -- otherwise the dry run is theater, not a gate.
    assert [name for name, _ in core_v1.log.calls] == ["delete_namespaced_pod"]


def test_restart_pod_reports_a_failed_real_call_explicitly():
    core_v1 = FakeCoreV1(delete_fails=True)
    result = execution.apply_action(None, core_v1, "demo", _plan("restart_pod"))
    assert result["applied"] is False
    assert result["dry_run_ok"] is True
    assert result["error"]


# --- scale_replicas -----------------------------------------------------

def test_scale_replicas_patches_to_the_planned_target():
    apps_v1 = FakeAppsV1()
    plan = _plan("scale_replicas", parameters={"current_replicas": 2, "target_replicas": 3})
    result = execution.apply_action(apps_v1, None, "demo", plan)
    assert result["applied"] is True
    assert result["detail"]["target_replicas"] == 3
    _, real_call = apps_v1.log.calls
    assert real_call[1]["body"]["spec"]["replicas"] == 3


def test_scale_replicas_without_a_target_replicas_parameter_is_refused():
    """Defense in depth: the Policy Engine should already have denied
    this, but Execution does not trust the Planner or the Policy
    Engine either -- the same posture the Policy Engine itself takes
    toward the Planner."""
    apps_v1 = FakeAppsV1()
    result = execution.apply_action(apps_v1, None, "demo", _plan("scale_replicas"))
    assert result["applied"] is False
    assert result["error"]
    assert apps_v1.log.calls == []


# --- rollback_deployment -----------------------------------------------------

def test_rollback_deployment_patches_to_the_previous_revisions_template():
    replicasets = [
        _ReplicaSet("checkout-aaa", revision="3", image="checkout:bad"),
        _ReplicaSet("checkout-bbb", revision="2", image="checkout:good"),
        _ReplicaSet("checkout-ccc", revision="1", image="checkout:older"),
    ]
    apps_v1 = FakeAppsV1(replicasets=replicasets)
    result = execution.apply_action(apps_v1, None, "demo", _plan("rollback_deployment"))
    assert result["applied"] is True
    assert result["detail"]["rolled_back_to_revision"] == "2"
    _list_call, _dry_run_call, real_call = apps_v1.log.calls
    assert real_call[1]["body"]["spec"]["template"]["spec"]["containers"][0]["image"] == "checkout:good"


def test_rollback_deployment_with_no_previous_revision_is_refused():
    replicasets = [_ReplicaSet("checkout-aaa", revision="1", image="checkout:only")]
    apps_v1 = FakeAppsV1(replicasets=replicasets)
    result = execution.apply_action(apps_v1, None, "demo", _plan("rollback_deployment"))
    assert result["applied"] is False
    assert "no previous revision" in result["error"].lower()


def test_rollback_deployment_dry_run_failure_prevents_the_real_patch():
    replicasets = [
        _ReplicaSet("checkout-aaa", revision="2", image="checkout:bad"),
        _ReplicaSet("checkout-bbb", revision="1", image="checkout:good"),
    ]
    apps_v1 = FakeAppsV1(replicasets=replicasets, dry_run_fails=True)
    result = execution.apply_action(apps_v1, None, "demo", _plan("rollback_deployment"))
    assert result["applied"] is False
    assert result["dry_run_ok"] is False
    patch_calls = [c for c in apps_v1.log.calls if c[0] == "patch_namespaced_deployment"]
    assert len(patch_calls) == 1  # dry run only, never the real patch


# --- catalog enforcement -----------------------------------------------------

def test_an_action_outside_the_catalog_is_refused_without_touching_the_cluster():
    apps_v1 = FakeAppsV1()
    core_v1 = FakeCoreV1()
    result = execution.apply_action(apps_v1, core_v1, "demo", _plan("delete_namespace"))
    assert result["applied"] is False
    assert "catalog" in result["error"].lower()
    assert apps_v1.log.calls == []
    assert core_v1.log.calls == []


def test_a_plan_with_no_target_is_refused():
    result = execution.apply_action(None, FakeCoreV1(), "demo", _plan("restart_pod", target=None))
    assert result["applied"] is False
    assert result["error"]


# --- shape -----------------------------------------------------

def test_a_successful_action_records_which_namespace_and_target_it_touched():
    core_v1 = FakeCoreV1()
    result = execution.apply_action(None, core_v1, "demo", _plan("restart_pod", target="checkout-abc"))
    assert result["namespace"] == "demo"
    assert result["target"] == "checkout-abc"
    assert result["action"] == "restart_pod"
