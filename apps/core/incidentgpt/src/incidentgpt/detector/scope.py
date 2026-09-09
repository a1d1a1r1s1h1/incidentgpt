"""Incident scope computation: combines the Infrastructure Topology
Graph (Phase 4.3) and Application Dependency Graph (Phase 4.4) so an
incident's scope includes not just the symptomatic pod but its
upstream callers and downstream dependencies.
"""
from __future__ import annotations

import datetime
from typing import Any

from incidentgpt.detector import dependency_graph, topology

# Matches the Context Builder's initial lookback window from the
# design spec; the +2m margin covers Tempo's observed ingestion
# latency (traces took up to ~15-30s to become searchable in testing).
LOOKBACK = datetime.timedelta(minutes=10)
LOOKAHEAD_MARGIN = datetime.timedelta(minutes=2)


def resolve_pod_name(v1: Any, namespace: str, workload: str) -> str:
    """Returns a pod name for `workload`, which may already be one.

    Pod-status triggers name a pod, because a pod is the thing that was
    OOMKilled. Service-level alerts -- latency, error rate -- cannot:
    they are computed over an aggregate, and the pod label is summed
    away in the process. Both still have to resolve to a concrete pod,
    because topology starts at a pod and walks up from there.

    Falls back to the workload string unchanged when nothing matches,
    so the caller sees the failure it would have seen anyway rather
    than a different one raised from here.
    """
    try:
        v1.read_namespaced_pod(name=workload, namespace=namespace)
        return workload
    except Exception:
        pass

    try:
        pods = v1.list_namespaced_pod(
            namespace=namespace, label_selector=f"app={workload}"
        ).items
    except Exception:
        return workload

    if not pods:
        return workload
    # Prefer a running pod: a service-level alert points at the workload
    # as a whole, and picking a terminating replica would resolve
    # topology against something already on its way out.
    running = [pod for pod in pods if (pod.status.phase if pod.status else None) == "Running"]
    return (running or pods)[0].metadata.name


def compute_scope(
    v1: Any,
    apps_v1: Any,
    discovery_v1: Any,
    tempo_base_url: str,
    namespace: str,
    workload: str,
    detected_at: datetime.datetime,
) -> dict[str, Any]:
    pod_name = resolve_pod_name(v1, namespace, workload)
    topo = topology.fetch_topology(v1, apps_v1, discovery_v1, namespace, pod_name)
    own_services = set(topo["services"])

    edges = dependency_graph.query_dependency_graph(
        tempo_base_url, detected_at - LOOKBACK, detected_at + LOOKAHEAD_MARGIN
    )
    upstream = {caller for caller, callee in edges if callee in own_services}
    downstream = {callee for caller, callee in edges if caller in own_services}

    return {
        "namespace": namespace,
        "pod": pod_name,
        "node": topo["node"],
        "replicaset": topo["replicaset"],
        "deployment": topo["deployment"],
        "services": sorted(own_services),
        "upstream_services": sorted(upstream),
        "downstream_services": sorted(downstream),
    }
