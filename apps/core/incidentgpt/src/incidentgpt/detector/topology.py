"""Infrastructure Topology Graph: given a pod, resolve
Service -> EndpointSlice -> Pod -> ReplicaSet -> Deployment (via
ownerReferences) and Pod -> Node directly.

Split the same way as watcher/mapping.py: `build_topology` is a pure
function over plain dicts (unit-testable with fixtures, no cluster or
mocked K8s client needed), and `fetch_topology` is the thin layer that
calls the real K8s API and hands its `.to_dict()` output to the pure
function.
"""
from __future__ import annotations

from typing import Any


def _owner_name(owner_references: list[dict[str, Any]] | None, kind: str) -> str | None:
    for ref in owner_references or []:
        if ref.get("kind") == kind:
            return ref.get("name")
    return None


def build_topology(
    pod: dict[str, Any],
    replicaset: dict[str, Any] | None,
    endpointslices: list[dict[str, Any]],
) -> dict[str, Any]:
    pod_metadata = pod["metadata"]
    pod_name = pod_metadata["name"]
    node_name = (pod.get("spec") or {}).get("node_name")

    replicaset_name = _owner_name(pod_metadata.get("owner_references"), "ReplicaSet")
    deployment_name = None
    if replicaset is not None:
        deployment_name = _owner_name(replicaset["metadata"].get("owner_references"), "Deployment")

    service_names: list[str] = []
    for endpoint_slice in endpointslices:
        service_name = (endpoint_slice["metadata"].get("labels") or {}).get("kubernetes.io/service-name")
        if service_name is None:
            continue
        for endpoint in endpoint_slice.get("endpoints") or []:
            target_ref = endpoint.get("target_ref") or {}
            if target_ref.get("kind") == "Pod" and target_ref.get("name") == pod_name:
                if service_name not in service_names:
                    service_names.append(service_name)
                break

    return {
        "pod": pod_name,
        "node": node_name,
        "replicaset": replicaset_name,
        "deployment": deployment_name,
        "services": service_names,
    }


def fetch_topology(v1: Any, apps_v1: Any, discovery_v1: Any, namespace: str, pod_name: str) -> dict[str, Any]:
    pod = v1.read_namespaced_pod(pod_name, namespace).to_dict()
    replicaset_name = _owner_name(pod["metadata"].get("owner_references"), "ReplicaSet")
    replicaset = None
    if replicaset_name:
        replicaset = apps_v1.read_namespaced_replica_set(replicaset_name, namespace).to_dict()
    endpointslices = [
        es.to_dict() for es in discovery_v1.list_namespaced_endpoint_slice(namespace).items
    ]
    return build_topology(pod, replicaset, endpointslices)
