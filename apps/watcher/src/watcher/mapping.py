"""Pure functions mapping Kubernetes objects (as `.to_dict()` output) to
k8s_resource_events rows. No I/O here on purpose -- this is the logic
Phase 3.4's unit tests target, without needing a real cluster or a
mocked K8s client, since these functions take and return plain dicts.
"""
from __future__ import annotations

import datetime
from typing import Any


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def _iso(value: Any) -> str | None:
    """A time as an ISO string. `observed_state` is stored as jsonb, which cannot hold a datetime object."""
    if value is None:
        return None
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


def pod_to_row(event_type: str, pod: dict[str, Any]) -> dict[str, Any]:
    metadata = pod["metadata"]
    statuses = (pod.get("status") or {}).get("container_statuses") or []

    container_states: list[dict[str, Any]] = []
    reason: str | None = None
    for cs in statuses:
        waiting = (cs.get("state") or {}).get("waiting")
        terminated = (cs.get("last_state") or {}).get("terminated")
        container_states.append(
            {
                "name": cs.get("name"),
                "ready": cs.get("ready"),
                "restart_count": cs.get("restart_count"),
                "waiting_reason": waiting.get("reason") if waiting else None,
                "last_terminated_reason": terminated.get("reason") if terminated else None,
                "last_terminated_exit_code": terminated.get("exit_code") if terminated else None,
                # When it finished. `lastState` outlives the termination (it stays on the pod for the pod's
                # whole life), so the trigger needs this to tell a new kill from an old one.
                "last_terminated_finished_at": _iso(terminated.get("finished_at")) if terminated else None,
            }
        )
        # Prefer a termination reason (e.g. OOMKilled) over a waiting
        # reason (e.g. CrashLoopBackOff) as the row's primary `reason`
        # when a container has both -- termination is the more direct
        # cause; waiting/back-off is a consequence of it.
        if reason is None and terminated and terminated.get("reason"):
            reason = terminated["reason"]
    if reason is None:
        for cs in statuses:
            waiting = (cs.get("state") or {}).get("waiting")
            if waiting and waiting.get("reason"):
                reason = waiting["reason"]
                break

    return {
        "timestamp": _now(),
        "resource_kind": "Pod",
        "namespace": metadata["namespace"],
        "resource_name": metadata["name"],
        "resource_uid": metadata["uid"],
        "event_type": event_type,
        "reason": reason,
        "observed_state": {"container_statuses": container_states},
        "resource_version": metadata.get("resource_version"),
    }


def event_to_row(event_type: str, event: dict[str, Any]) -> dict[str, Any] | None:
    """Only Warning-type Events are kept (FailedScheduling, BackOff,
    FailedMount, Unhealthy, and other warnings) -- Normal events (e.g.
    Scheduled, Pulled) aren't relevant to incident diagnosis."""
    if event.get("type") != "Warning":
        return None

    metadata = event["metadata"]
    involved = event.get("involved_object") or {}
    return {
        "timestamp": _now(),
        "resource_kind": "Event",
        "namespace": metadata["namespace"],
        "resource_name": metadata["name"],
        "resource_uid": metadata["uid"],
        "event_type": event_type,
        "reason": event.get("reason"),
        "observed_state": {
            "message": event.get("message"),
            "count": event.get("count"),
            "involved_object": {
                "kind": involved.get("kind"),
                "name": involved.get("name"),
                "uid": involved.get("uid"),
            },
        },
        "resource_version": metadata.get("resource_version"),
    }


def deployment_to_row(event_type: str, deployment: dict[str, Any]) -> dict[str, Any]:
    metadata = deployment["metadata"]
    spec = deployment.get("spec") or {}
    status = deployment.get("status") or {}
    containers = ((spec.get("template") or {}).get("spec") or {}).get("containers") or []

    return {
        "timestamp": _now(),
        "resource_kind": "Deployment",
        "namespace": metadata["namespace"],
        "resource_name": metadata["name"],
        "resource_uid": metadata["uid"],
        "event_type": event_type,
        "reason": None,
        "observed_state": {
            "replicas_spec": spec.get("replicas"),
            "replicas_ready": status.get("ready_replicas"),
            "images": [c.get("image") for c in containers],
            "generation": metadata.get("generation"),
        },
        "resource_version": metadata.get("resource_version"),
    }


def replicaset_to_row(event_type: str, replicaset: dict[str, Any]) -> dict[str, Any]:
    metadata = replicaset["metadata"]
    spec = replicaset.get("spec") or {}
    status = replicaset.get("status") or {}
    containers = ((spec.get("template") or {}).get("spec") or {}).get("containers") or []
    owner_refs = metadata.get("owner_references") or []

    return {
        "timestamp": _now(),
        "resource_kind": "ReplicaSet",
        "namespace": metadata["namespace"],
        "resource_name": metadata["name"],
        "resource_uid": metadata["uid"],
        "event_type": event_type,
        "reason": None,
        "observed_state": {
            "replicas_spec": spec.get("replicas"),
            "replicas_ready": status.get("ready_replicas"),
            "images": [c.get("image") for c in containers],
            "owner_deployment": next(
                (o.get("name") for o in owner_refs if o.get("kind") == "Deployment"), None
            ),
        },
        "resource_version": metadata.get("resource_version"),
    }
