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


def compute_scope(
    v1: Any,
    apps_v1: Any,
    discovery_v1: Any,
    tempo_base_url: str,
    namespace: str,
    pod_name: str,
    detected_at: datetime.datetime,
) -> dict[str, Any]:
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
