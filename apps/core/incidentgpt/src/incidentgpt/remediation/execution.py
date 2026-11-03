"""Execution Service: applies an approved remediation plan.

Always through the typed Kubernetes API client, never by shelling out
to `kubectl` -- every request this module makes is a specific,
inspectable method call with structured, typed parameters, not a
string a shell interprets. And always dry-run first: each action calls
the same API method twice, once with `dry_run="All"` and once for
real, and a dry-run failure stops here rather than reaching the real
call. This is the design spec's final Policy Engine pipeline stage --
performed here, not inside policy/engine.py, because it needs a live
connection to the specific target object that the Policy Engine
deliberately does not hold.

This module does not trust its caller. The Policy Engine should
already have denied an out-of-catalog action or an out-of-bounds
parameter before anything reaches here -- but re-checking costs little
and a bug in the Policy Engine must not be the only thing standing
between an incident and an unbounded scale-up. The same posture the
Policy Engine takes toward the Planner, this module takes toward
everything upstream of it.

Never raises past its own boundary. Every path returns an outcome
dict with an explicit `applied` boolean and, on failure, a human-
readable `error` -- never an exception the caller has to remember to
catch, and never a result that could be mistaken for success.
"""
from __future__ import annotations

import datetime
from typing import Any

from kubernetes.client import ApiClient
from kubernetes.client.rest import ApiException

from incidentgpt.remediation.catalog import RISK_LEVELS

REVISION_ANNOTATION = "deployment.kubernetes.io/revision"

# The Kubernetes client takes `dry_run` as a STRING. Passed a list (`["All"]`) it sends `dryRun=['All']`, which
# a real API server answers with `422 Unprocessable Entity`: on the first live approval every action's dry run
# failed that way, so none could ever apply. Fake clients that accepted anything, and a test that pinned the
# list, never noticed. Use this constant, never a literal list.
DRY_RUN = "All"


def _outcome(action: str | None, target: str | None, namespace: str, **fields: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "action": action,
        "target": target,
        "namespace": namespace,
        "applied": False,
        "dry_run_ok": None,
        "error": None,
        "detail": {},
        # Recorded even on failure -- a failed attempt still happened at
        # a specific time, and Verification needs to know where its
        # "after" window starts.
        "executed_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }
    base.update(fields)
    return base


def _api_error(exc: ApiException) -> str:
    return f"{exc.status} {exc.reason}".strip()


def _the_pod_to_restart(
    apps_v1: Any, core_v1: Any, namespace: str, deployment: str
) -> tuple[str | None, str | None]:
    """`(pod name, None)`, or `(None, why there is none)`.

    A plan's target is a DEPLOYMENT name (the Planner uses `scope.deployment` for every action), but
    `restart_pod` deletes a pod, and no pod is called "payment": it is "payment-569747db9f-4ljvz". Deleting
    a pod named like the deployment could never work against a real cluster, and the Execution Service's
    tests, which used fake clients, never said so. So find the deployment's own pod from its label selector.

    Exactly one pod. With several there is no telling which one the plan meant, and deleting them together
    would be an outage, so it refuses and touches nothing (fail closed, like every gate here).
    """
    try:
        selector = apps_v1.read_namespaced_deployment(
            name=deployment, namespace=namespace
        ).spec.selector.match_labels or {}
    except ApiException as exc:
        return None, _api_error(exc)
    if not selector:
        return None, f"deployment '{deployment}' has no label selector to find its pod by"
    label_selector = ",".join(f"{key}={value}" for key, value in sorted(selector.items()))
    try:
        pods = core_v1.list_namespaced_pod(namespace=namespace, label_selector=label_selector).items
    except ApiException as exc:
        return None, _api_error(exc)
    # A pod that is already terminating is on its way out: restarting it again would do nothing.
    names = [pod.metadata.name for pod in pods if pod.metadata.deletion_timestamp is None]
    if not names:
        return None, f"deployment '{deployment}' has no pod to restart"
    if len(names) > 1:
        return None, f"deployment '{deployment}' has {len(names)} pods; restart_pod restarts exactly one"
    return names[0], None


def _apply_restart_pod(apps_v1: Any, core_v1: Any, namespace: str, target: str) -> dict[str, Any]:
    pod, why_not = _the_pod_to_restart(apps_v1, core_v1, namespace, target)
    if pod is None:
        return _outcome("restart_pod", target, namespace, error=why_not)
    detail = {"pod": pod}

    try:
        core_v1.delete_namespaced_pod(name=pod, namespace=namespace, dry_run=DRY_RUN)
    except ApiException as exc:
        return _outcome(
            "restart_pod", target, namespace, dry_run_ok=False, error=_api_error(exc), detail=detail
        )

    try:
        core_v1.delete_namespaced_pod(name=pod, namespace=namespace, dry_run=None)
    except ApiException as exc:
        return _outcome(
            "restart_pod", target, namespace, dry_run_ok=True, error=_api_error(exc), detail=detail
        )

    return _outcome("restart_pod", target, namespace, applied=True, dry_run_ok=True, detail=detail)


def _apply_scale_replicas(apps_v1: Any, namespace: str, target: str, parameters: dict[str, Any]) -> dict[str, Any]:
    if "target_replicas" not in parameters:
        return _outcome(
            "scale_replicas", target, namespace,
            error="scale_replicas plan is missing 'target_replicas'",
        )
    target_replicas = parameters["target_replicas"]
    body = {"spec": {"replicas": target_replicas}}

    try:
        apps_v1.patch_namespaced_deployment_scale(
            name=target, namespace=namespace, body=body, dry_run=DRY_RUN
        )
    except ApiException as exc:
        return _outcome(
            "scale_replicas", target, namespace, dry_run_ok=False, error=_api_error(exc)
        )

    try:
        apps_v1.patch_namespaced_deployment_scale(
            name=target, namespace=namespace, body=body, dry_run=None
        )
    except ApiException as exc:
        return _outcome(
            "scale_replicas", target, namespace, dry_run_ok=True, error=_api_error(exc)
        )

    return _outcome(
        "scale_replicas", target, namespace,
        applied=True, dry_run_ok=True, detail={"target_replicas": target_replicas},
    )


def _previous_revision_template(
    apps_v1: Any, namespace: str, target: str
) -> tuple[str, dict[str, Any]] | None:
    """The ReplicaSet with the highest revision number strictly below
    the current highest -- "current" is inferred from the data itself
    (the max revision present) rather than read separately from the
    Deployment, since every ReplicaSet this Deployment ever owned
    carries its own revision number already."""
    result = apps_v1.list_namespaced_replica_set(
        namespace=namespace, label_selector=f"app={target}"
    )
    revisioned = []
    for replicaset in result.items:
        annotations = getattr(replicaset.metadata, "annotations", None) or {}
        revision = annotations.get(REVISION_ANNOTATION)
        if revision is None:
            continue
        try:
            revisioned.append((int(revision), revision, replicaset))
        except ValueError:
            continue
    if len(revisioned) < 2:
        return None

    revisioned.sort(key=lambda item: item[0], reverse=True)
    _current_num, _current_rev, _current_rs = revisioned[0]
    _previous_num, previous_rev, previous_rs = revisioned[1]
    # The client's own JSON form (camelCase names, no nulls). `.to_dict()` has Python-style names
    # (`env_from`, `image_pull_policy`) and nulls, which a real API server answers with 500: rollback never
    # applied until this, and a fake client that accepted anything could not say so.
    return previous_rev, ApiClient().sanitize_for_serialization(previous_rs.spec.template)


def _pods_being_replaced(apps_v1: Any, core_v1: Any, namespace: str, deployment: str) -> list[str]:
    """The names of the deployment's pods right now, recorded before a rollback replaces them.

    After a rollback the broken pods are removed, and while they go the watcher records their last updates, which
    still say ImagePullBackOff. Verification counts start failures after the fix, so without these names it would
    read the dying pods as a rollback that did not work. It leaves out only the ones that are gone by then.

    Best effort: a failure here must never stop a rollback, so it returns an empty list (and does nothing when
    there is no cluster client).
    """
    if core_v1 is None:
        return []
    try:
        selector = apps_v1.read_namespaced_deployment(
            name=deployment, namespace=namespace
        ).spec.selector.match_labels or {}
        if not selector:
            return []
        label_selector = ",".join(f"{key}={value}" for key, value in sorted(selector.items()))
        pods = core_v1.list_namespaced_pod(namespace=namespace, label_selector=label_selector).items
        return sorted(pod.metadata.name for pod in pods)
    except Exception:
        return []


def _apply_rollback_deployment(apps_v1: Any, core_v1: Any, namespace: str, target: str) -> dict[str, Any]:
    found = _previous_revision_template(apps_v1, namespace, target)
    if found is None:
        return _outcome(
            "rollback_deployment", target, namespace,
            error="no previous revision to roll back to",
        )
    revision, template = found
    replaced_pods = _pods_being_replaced(apps_v1, core_v1, namespace, target)
    body = {"spec": {"template": template}}

    try:
        apps_v1.patch_namespaced_deployment(
            name=target, namespace=namespace, body=body, dry_run=DRY_RUN
        )
    except ApiException as exc:
        return _outcome(
            "rollback_deployment", target, namespace, dry_run_ok=False, error=_api_error(exc)
        )

    try:
        apps_v1.patch_namespaced_deployment(
            name=target, namespace=namespace, body=body, dry_run=None
        )
    except ApiException as exc:
        return _outcome(
            "rollback_deployment", target, namespace, dry_run_ok=True, error=_api_error(exc)
        )

    return _outcome(
        "rollback_deployment", target, namespace,
        applied=True, dry_run_ok=True,
        detail={"rolled_back_to_revision": revision, "replaced_pods": replaced_pods},
    )


def apply_action(apps_v1: Any, core_v1: Any, namespace: str, plan: dict[str, Any]) -> dict[str, Any]:
    """Applies one plan and returns its outcome. Never raises."""
    action = plan.get("action")
    target = plan.get("target")

    if action not in RISK_LEVELS:
        return _outcome(action, target, namespace, error=f"'{action}' is not in the remediation catalog")
    if not target:
        return _outcome(action, target, namespace, error="plan has no target")

    if action == "restart_pod":
        return _apply_restart_pod(apps_v1, core_v1, namespace, target)
    if action == "scale_replicas":
        return _apply_scale_replicas(apps_v1, namespace, target, plan.get("parameters") or {})
    if action == "rollback_deployment":
        return _apply_rollback_deployment(apps_v1, core_v1, namespace, target)

    # Unreachable while RISK_LEVELS and this dispatch stay in sync;
    # explicit rather than falling through, so a future catalog
    # addition without a matching branch here fails loudly in tests
    # rather than silently doing nothing.
    return _outcome(action, target, namespace, error=f"'{action}' has no execution handler")
