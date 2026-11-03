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

The fakes must be as strict as the real client where it matters. The
first live approval failed with `422 Unprocessable Entity` on every
action: the executor passed `dry_run=["All"]` (a list) and the client
takes the string `"All"`, a malformed value the API server rejects.
Fakes that accepted anything never noticed, and a test even pinned the
list. So the fakes below reject a non-string `dry_run` the way the
server does. And a plan's target is a DEPLOYMENT name: `restart_pod`
must find that deployment's pod, not delete a pod called "payment".
"""
from __future__ import annotations

import pytest
from kubernetes.client.rest import ApiException

from incidentgpt.remediation import execution


def _reject_malformed(dry_run):
    """What the real client sends for a list is `dryRun=['All']`, which the API server answers with 422."""
    if dry_run is not None and not isinstance(dry_run, str):
        raise ApiException(status=422, reason="Unprocessable Entity")


class _CallLog:
    def __init__(self):
        self.calls = []

    def record(self, call_name, **kwargs):
        self.calls.append((call_name, kwargs))


class _ReplicaSetSpec:
    def __init__(self, image):
        # A plain dict is what `ApiClient.sanitize_for_serialization` leaves as it is; a real
        # `V1PodTemplateSpec` is covered by the test below that uses the client's own models.
        self.template = {"spec": {"containers": [{"image": image}]}}


class _ReplicaSet:
    def __init__(self, name, revision, image):
        self.metadata = type(
            "M", (), {"name": name, "annotations": {"deployment.kubernetes.io/revision": revision}}
        )()
        self.spec = _ReplicaSetSpec(image)


class _Pod:
    def __init__(self, name, terminating=False):
        self.metadata = type(
            "M",
            (),
            {"name": name, "deletion_timestamp": "2026-10-29T21:00:00Z" if terminating else None},
        )()


class FakeAppsV1:
    """Enough of AppsV1Api to exercise restart_pod, scale_replicas and
    rollback_deployment without a cluster."""

    def __init__(
        self,
        replicasets=None,
        dry_run_fails=False,
        patch_fails=False,
        selector=None,
        deployment_missing=False,
    ):
        self.log = _CallLog()
        self._replicasets = replicasets or []
        self.dry_run_fails = dry_run_fails
        self.patch_fails = patch_fails
        self.selector = {"app": "checkout"} if selector is None else selector
        self.deployment_missing = deployment_missing

    def read_namespaced_deployment(self, name, namespace):
        self.log.record("read_namespaced_deployment", name=name, namespace=namespace)
        if self.deployment_missing:
            raise ApiException(status=404, reason="Not Found")
        selector = type("S", (), {"match_labels": self.selector})()
        return type("D", (), {"spec": type("Sp", (), {"selector": selector})()})()

    def list_namespaced_replica_set(self, namespace, label_selector=None):
        self.log.record("list_namespaced_replica_set", namespace=namespace)
        return type("L", (), {"items": self._replicasets})()

    def patch_namespaced_deployment(self, name, namespace, body, dry_run=None):
        self.log.record("patch_namespaced_deployment", name=name, body=body, dry_run=dry_run)
        _reject_malformed(dry_run)
        if dry_run and self.dry_run_fails:
            raise ApiException(status=422, reason="dry run rejected")
        if not dry_run and self.patch_fails:
            raise ApiException(status=500, reason="patch failed")
        return {}

    def patch_namespaced_deployment_scale(self, name, namespace, body, dry_run=None):
        self.log.record(
            "patch_namespaced_deployment_scale", name=name, body=body, dry_run=dry_run
        )
        _reject_malformed(dry_run)
        if dry_run and self.dry_run_fails:
            raise ApiException(status=422, reason="dry run rejected")
        if not dry_run and self.patch_fails:
            raise ApiException(status=500, reason="patch failed")
        return {}


class FakeCoreV1:
    def __init__(
        self,
        dry_run_fails=False,
        delete_fails=False,
        pods=("checkout-5d8f-abcde",),
        terminating=(),
    ):
        self.log = _CallLog()
        self.dry_run_fails = dry_run_fails
        self.delete_fails = delete_fails
        self.pods = pods
        self.terminating = terminating

    def list_namespaced_pod(self, namespace, label_selector=None):
        self.log.record("list_namespaced_pod", namespace=namespace, label_selector=label_selector)
        items = [_Pod(name) for name in self.pods] + [
            _Pod(name, terminating=True) for name in self.terminating
        ]
        return type("L", (), {"items": items})()

    def delete_namespaced_pod(self, name, namespace, dry_run=None):
        self.log.record("delete_namespaced_pod", name=name, dry_run=dry_run)
        _reject_malformed(dry_run)
        if dry_run and self.dry_run_fails:
            raise ApiException(status=422, reason="dry run rejected")
        if not dry_run and self.delete_fails:
            raise ApiException(status=500, reason="delete failed")
        return {}


def _plan(action, target="checkout", parameters=None):
    return {"action": action, "target": target, "parameters": parameters or {}}


def _deletes(core_v1):
    return [kwargs for name, kwargs in core_v1.log.calls if name == "delete_namespaced_pod"]


# --- restart_pod -----------------------------------------------------

def test_restart_pod_deletes_the_deployments_pod_not_a_pod_named_like_the_deployment():
    core_v1 = FakeCoreV1(pods=("checkout-5d8f-abcde",))
    apps_v1 = FakeAppsV1(selector={"app": "checkout", "tier": "web"})
    result = execution.apply_action(apps_v1, core_v1, "demo", _plan("restart_pod"))
    assert result["applied"] is True
    # The plan's target stays the deployment; the pod that was actually restarted is recorded.
    assert result["target"] == "checkout"
    assert result["detail"] == {"pod": "checkout-5d8f-abcde"}
    listed = next(kwargs for name, kwargs in core_v1.log.calls if name == "list_namespaced_pod")
    assert listed["label_selector"] == "app=checkout,tier=web"
    assert [d["name"] for d in _deletes(core_v1)] == ["checkout-5d8f-abcde"] * 2


def test_restart_pod_dry_runs_before_the_real_delete():
    core_v1 = FakeCoreV1()
    result = execution.apply_action(FakeAppsV1(), core_v1, "demo", _plan("restart_pod"))
    assert result["applied"] is True
    dry_run_call, real_call = _deletes(core_v1)
    assert dry_run_call["dry_run"] == "All"
    assert real_call["dry_run"] is None


def test_restart_pod_is_not_applied_when_the_dry_run_fails():
    core_v1 = FakeCoreV1(dry_run_fails=True)
    result = execution.apply_action(FakeAppsV1(), core_v1, "demo", _plan("restart_pod"))
    assert result["applied"] is False
    assert result["dry_run_ok"] is False
    assert result["error"]
    # The dry run failing must stop the real call, not merely be noted
    # alongside it -- otherwise the dry run is theater, not a gate.
    assert len(_deletes(core_v1)) == 1


def test_restart_pod_reports_a_failed_real_call_explicitly():
    core_v1 = FakeCoreV1(delete_fails=True)
    result = execution.apply_action(FakeAppsV1(), core_v1, "demo", _plan("restart_pod"))
    assert result["applied"] is False
    assert result["dry_run_ok"] is True
    assert result["error"]


def test_restart_pod_ignores_a_pod_that_is_already_terminating():
    core_v1 = FakeCoreV1(pods=("checkout-new-1",), terminating=("checkout-old-0",))
    result = execution.apply_action(FakeAppsV1(), core_v1, "demo", _plan("restart_pod"))
    assert result["applied"] is True
    assert {d["name"] for d in _deletes(core_v1)} == {"checkout-new-1"}


def test_restart_pod_refuses_a_deployment_that_does_not_exist():
    core_v1 = FakeCoreV1()
    result = execution.apply_action(
        FakeAppsV1(deployment_missing=True), core_v1, "demo", _plan("restart_pod")
    )
    assert result["applied"] is False
    assert "404" in result["error"]
    assert core_v1.log.calls == []


def test_restart_pod_refuses_a_deployment_with_no_selector():
    core_v1 = FakeCoreV1()
    result = execution.apply_action(FakeAppsV1(selector={}), core_v1, "demo", _plan("restart_pod"))
    assert result["applied"] is False
    assert "selector" in result["error"].lower()
    assert core_v1.log.calls == []


def test_restart_pod_refuses_when_the_deployment_has_no_pod():
    core_v1 = FakeCoreV1(pods=())
    result = execution.apply_action(FakeAppsV1(), core_v1, "demo", _plan("restart_pod"))
    assert result["applied"] is False
    assert "no pod" in result["error"].lower()
    assert _deletes(core_v1) == []


def test_restart_pod_fails_closed_when_the_deployment_has_several_pods():
    """It restarts exactly one pod. With several there is no telling which one the plan meant, and
    deleting them all together would be an outage, so it refuses and touches nothing."""
    core_v1 = FakeCoreV1(pods=("checkout-a", "checkout-b"))
    result = execution.apply_action(FakeAppsV1(), core_v1, "demo", _plan("restart_pod"))
    assert result["applied"] is False
    assert "2 pods" in result["error"]
    assert _deletes(core_v1) == []


# --- scale_replicas -----------------------------------------------------

def test_scale_replicas_patches_to_the_planned_target():
    apps_v1 = FakeAppsV1()
    plan = _plan("scale_replicas", parameters={"current_replicas": 2, "target_replicas": 3})
    result = execution.apply_action(apps_v1, None, "demo", plan)
    assert result["applied"] is True
    assert result["detail"]["target_replicas"] == 3
    dry_run_call, real_call = apps_v1.log.calls
    assert dry_run_call[1]["dry_run"] == "All"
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
    _list_call, dry_run_call, real_call = apps_v1.log.calls
    assert dry_run_call[1]["dry_run"] == "All"
    assert real_call[1]["body"]["spec"]["template"]["spec"]["containers"][0]["image"] == "checkout:good"


def test_rollback_records_the_pods_it_is_replacing_so_verification_can_leave_them_out():
    """After a rollback the broken pods are removed and their dying updates still say ImagePullBackOff. The
    execution record names them, so Verification can leave out the ones that are gone (see the verify route)."""
    replicasets = [
        _ReplicaSet("payment-bad", revision="3", image="payment:bad"),
        _ReplicaSet("payment-good", revision="2", image="payment:good"),
    ]
    apps_v1 = FakeAppsV1(replicasets=replicasets, selector={"app": "payment"})
    core_v1 = FakeCoreV1(pods=("payment-bad-xyz", "payment-good-abc"), terminating=("payment-old-def",))

    result = execution.apply_action(apps_v1, core_v1, "demo", _plan("rollback_deployment", "payment"))

    assert result["applied"] is True
    assert result["detail"]["rolled_back_to_revision"] == "2"
    assert result["detail"]["replaced_pods"] == ["payment-bad-xyz", "payment-good-abc", "payment-old-def"]
    listed = next(kwargs for name, kwargs in core_v1.log.calls if name == "list_namespaced_pod")
    assert listed["label_selector"] == "app=payment"


def test_rollback_still_applies_when_the_pods_cannot_be_listed():
    """Bookkeeping must never stop a rollback."""

    class BrokenCore(FakeCoreV1):
        def list_namespaced_pod(self, namespace, label_selector=None):
            raise ApiException(status=500, reason="boom")

    replicasets = [
        _ReplicaSet("payment-bad", revision="3", image="payment:bad"),
        _ReplicaSet("payment-good", revision="2", image="payment:good"),
    ]
    result = execution.apply_action(
        FakeAppsV1(replicasets=replicasets), BrokenCore(), "demo", _plan("rollback_deployment", "payment")
    )

    assert result["applied"] is True
    assert result["detail"]["replaced_pods"] == []


def test_rollback_sends_the_template_as_json_the_api_accepts_not_as_python_field_names():
    """Regression: the patch body used `template.to_dict()`, which has Python-style names (`env_from`,
    `image_pull_policy`) and nulls. A real API server answered 500 to that, so rollback never applied.
    The client's own serializer gives the camelCase JSON form, without the nulls."""
    from kubernetes import client as k8s

    template = k8s.V1PodTemplateSpec(
        metadata=k8s.V1ObjectMeta(labels={"app": "checkout"}),
        spec=k8s.V1PodSpec(
            containers=[
                k8s.V1Container(
                    name="checkout",
                    image="checkout:good",
                    image_pull_policy="IfNotPresent",
                    env_from=[
                        k8s.V1EnvFromSource(config_map_ref=k8s.V1ConfigMapEnvSource(name="cfg"))
                    ],
                )
            ]
        ),
    )
    previous = _ReplicaSet("checkout-bbb", revision="1", image="unused")
    previous.spec.template = template
    current = _ReplicaSet("checkout-aaa", revision="2", image="checkout:bad")
    apps_v1 = FakeAppsV1(replicasets=[current, previous])

    result = execution.apply_action(apps_v1, None, "demo", _plan("rollback_deployment"))

    assert result["applied"] is True
    sent = apps_v1.log.calls[-1][1]["body"]["spec"]["template"]
    container = sent["spec"]["containers"][0]
    assert container["imagePullPolicy"] == "IfNotPresent"
    assert container["envFrom"] == [{"configMapRef": {"name": "cfg"}}]
    assert "image_pull_policy" not in container and "env_from" not in container
    assert None not in container.values()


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


# --- every action, against a client as strict as the real one -----------------


@pytest.mark.parametrize(
    "plan",
    [
        _plan("restart_pod"),
        _plan("scale_replicas", parameters={"current_replicas": 1, "target_replicas": 2}),
        _plan("rollback_deployment"),
    ],
    ids=lambda plan: plan["action"],
)
def test_every_action_gets_past_a_client_that_rejects_a_malformed_dry_run(plan):
    """Regression for the first live approval: `dry_run=["All"]` was answered with 422 by a real API
    server for restart_pod, scale_replicas and rollback_deployment alike, so none could ever apply."""
    replicasets = [
        _ReplicaSet("checkout-aaa", revision="2", image="checkout:bad"),
        _ReplicaSet("checkout-bbb", revision="1", image="checkout:good"),
    ]
    result = execution.apply_action(
        FakeAppsV1(replicasets=replicasets), FakeCoreV1(), "demo", plan
    )
    assert result["error"] is None, result
    assert result["applied"] is True
    assert result["dry_run_ok"] is True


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
    result = execution.apply_action(
        FakeAppsV1(), FakeCoreV1(), "demo", _plan("restart_pod", target="checkout")
    )
    assert result["namespace"] == "demo"
    assert result["target"] == "checkout"
    assert result["action"] == "restart_pod"
