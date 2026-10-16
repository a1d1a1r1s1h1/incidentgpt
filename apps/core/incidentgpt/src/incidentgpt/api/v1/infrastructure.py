"""Infrastructure and resource views for /api/v1, read from Prometheus.

node-exporter gives per-node CPU, memory and network; kube-state-metrics gives cluster-wide
Kubernetes health and where pods run. Prometheus is already how the console reads telemetry,
and it needs no extra Kubernetes permissions, so this adds a read path, not a new privilege.

The one rule that shapes everything here: **nothing is invented**. A query that fails, a payload
that is malformed, a value that is not a finite number, or a result that is empty where a real
cluster cannot be empty, makes THAT part null and names it in `unavailable`. It is never a zero,
a default or a plausible number. Parts fail independently, so one broken query does not blank
the others, and Prometheus being down is a normal 200 with everything null, not a 500.
"""

from __future__ import annotations

import datetime
import logging
import math
from collections import defaultdict
from collections.abc import Callable
from typing import Any, Protocol

import httpx

from incidentgpt.api.v1 import schemas

logger = logging.getLogger("incidentgpt.api.v1.infrastructure")


class PrometheusLike(Protocol):
    def query(self, query: str) -> dict[str, Any]: ...

    def query_range(
        self, query: str, start: datetime.datetime, end: datetime.datetime, step: str = "15s"
    ) -> dict[str, Any]: ...


class PromError(Exception):
    """A Prometheus answer that cannot be trusted (malformed, non-numeric, or impossibly empty)."""


# --- the queries ---------------------------------------------------------------------------
# Kept as module constants so the tests can state exactly what is asked.

Q_NODE_READY = 'kube_node_status_condition{condition="Ready",status="true"}'
Q_NODE_PRESSURE = (
    'kube_node_status_condition{condition=~"MemoryPressure|DiskPressure|PIDPressure",status="true"} == 1'
)
Q_PODS_BY_PHASE = "sum by (phase) (kube_pod_status_phase == 1)"
Q_PODS_RESTARTING = (
    "count(sum by (namespace, pod) (increase(kube_pod_container_status_restarts_total[10m])) > 0)"
)
Q_DEPLOYMENTS_TOTAL = "count(kube_deployment_spec_replicas)"
Q_DEPLOYMENTS_AVAILABLE = (
    "count(kube_deployment_status_replicas_available >= kube_deployment_spec_replicas)"
)
Q_DEPLOY_SPEC = 'kube_deployment_spec_replicas{{namespace="{ns}"}}'
Q_DEPLOY_AVAILABLE = 'kube_deployment_status_replicas_available{{namespace="{ns}"}}'
Q_POD_PLACEMENT = 'kube_pod_info{{namespace="{ns}"}}'
Q_REPLICASET_OWNER = 'kube_replicaset_owner{{namespace="{ns}",owner_kind="Deployment"}}'

Q_NODE_NAMES = "node_uname_info"
Q_CPU_PERCENT = '100 * (1 - avg by (instance) (rate(node_cpu_seconds_total{mode="idle"}[2m])))'
Q_MEMORY_PERCENT = "100 * (1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes)"
# The physical interface only: loopback and the virtual devices pods and overlays create
# would count the same traffic again.
_REAL_DEVICES = 'device!~"lo|veth.*|docker.*|cni.*|flannel.*|cali.*|br-.*"'
Q_NET_RX_BYTES = f"sum(rate(node_network_receive_bytes_total{{{_REAL_DEVICES}}}[2m]))"
Q_NET_TX_BYTES = f"sum(rate(node_network_transmit_bytes_total{{{_REAL_DEVICES}}}[2m]))"
Q_NET_ERRORS = (
    f"sum(rate(node_network_receive_errs_total{{{_REAL_DEVICES}}}[2m])) "
    f"+ sum(rate(node_network_transmit_errs_total{{{_REAL_DEVICES}}}[2m]))"
)


# --- reading Prometheus' answers, strictly -------------------------------------------------


def _result(payload: Any, kind: str) -> list[Any]:
    if not isinstance(payload, dict) or payload.get("status") != "success":
        raise PromError("not a successful answer")
    data = payload.get("data")
    if not isinstance(data, dict) or data.get("resultType") != kind:
        raise PromError(f"not a {kind}")
    result = data.get("result")
    if not isinstance(result, list):
        raise PromError("no result list")
    return result


def _finite(raw: Any) -> float:
    try:
        number = float(raw)
    except (TypeError, ValueError) as error:
        raise PromError("not a number") from error
    if not math.isfinite(number):
        raise PromError("not a finite number")
    return number


def _vector(payload: Any) -> list[tuple[dict[str, str], float]]:
    rows = []
    for series in _result(payload, "vector"):
        metric = series.get("metric") if isinstance(series, dict) else None
        value = series.get("value") if isinstance(series, dict) else None
        if not isinstance(metric, dict) or not isinstance(value, list | tuple) or len(value) != 2:
            raise PromError("malformed series")
        rows.append((metric, _finite(value[1])))
    return rows


def _matrix(payload: Any) -> list[tuple[dict[str, str], list[tuple[float, float]]]]:
    """Series with only their finite points: a non-numeric point is dropped, never zeroed."""
    rows = []
    for series in _result(payload, "matrix"):
        metric = series.get("metric") if isinstance(series, dict) else None
        values = series.get("values") if isinstance(series, dict) else None
        if not isinstance(metric, dict) or not isinstance(values, list):
            raise PromError("malformed series")
        points = []
        for pair in values:
            if not isinstance(pair, list | tuple) or len(pair) != 2:
                raise PromError("malformed point")
            try:
                points.append((float(pair[0]), _finite(pair[1])))
            except PromError:
                continue
        rows.append((metric, points))
    return rows


def _single(payload: Any) -> float | None:
    """The one value of a count()/sum() query, or None if the vector is empty."""
    rows = _vector(payload)
    return rows[0][1] if rows else None


def _part(name: str, build: Callable[[], Any], unavailable: list[str]) -> Any:
    """Run one part; on any trouble the part is null and named, and the rest carry on."""
    try:
        return build()
    except (httpx.HTTPError, PromError) as error:
        # The type only: an error's text could carry a URL or credentials.
        logger.warning("%s unavailable (%s)", name, type(error).__name__)
        unavailable.append(name)
        return None


# --- /api/v1/infrastructure ----------------------------------------------------------------


def _read_nodes(prom: PrometheusLike) -> list[schemas.NodeHealth]:
    ready: dict[str, bool] = {}
    for metric, value in _vector(prom.query(Q_NODE_READY)):
        name = metric.get("node")
        if name:
            ready[name] = ready.get(name, False) or value >= 1
    if not ready:
        # "0 of 0 nodes" is a cluster that cannot exist: an empty answer means we could not see.
        raise PromError("no nodes reported")
    pressure: dict[str, set[str]] = defaultdict(set)
    for metric, _ in _vector(prom.query(Q_NODE_PRESSURE)):
        if metric.get("node") and metric.get("condition"):
            pressure[metric["node"]].add(metric["condition"])
    return [
        schemas.NodeHealth(name=name, ready=ready[name], pressure=sorted(pressure.get(name, ())))
        for name in sorted(ready)
    ]


def _read_kube(prom: PrometheusLike, nodes: list[schemas.NodeHealth] | None) -> schemas.KubeHealth:
    if nodes is None:
        raise PromError("nodes unavailable")
    by_phase = {metric.get("phase", ""): value for metric, value in _vector(prom.query(Q_PODS_BY_PHASE))}
    restarting = int(_single(prom.query(Q_PODS_RESTARTING)) or 0)  # no result = none restarting
    running = int(by_phase.get("Running", 0))
    total = _single(prom.query(Q_DEPLOYMENTS_TOTAL))
    available = _single(prom.query(Q_DEPLOYMENTS_AVAILABLE))
    if total is None:
        raise PromError("no deployments reported")
    available_count = int(available or 0)
    ready_nodes = sum(1 for node in nodes if node.ready)
    return schemas.KubeHealth(
        pods=schemas.PodCounts(
            # Restarting pods are Running too; subtract them so the four counts partition the pods.
            running=max(0, running - restarting),
            pending=int(by_phase.get("Pending", 0)),
            failed=int(by_phase.get("Failed", 0) + by_phase.get("Unknown", 0)),
            restarting=restarting,
        ),
        nodes=schemas.NodeCounts(ready=ready_nodes, not_ready=len(nodes) - ready_nodes),
        deployments=schemas.DeploymentCounts(
            available=available_count, degraded=max(0, int(total) - available_count)
        ),
    )


def _workload_status(desired: float, available: float) -> str:
    if desired <= 0:
        return "unknown"  # scaled to zero: neither healthy nor failing
    if available >= desired:
        return "healthy"
    return "critical" if available <= 0 else "degraded"


def _read_topology(
    prom: PrometheusLike, nodes: list[schemas.NodeHealth] | None, namespace: str
) -> schemas.Topology:
    if nodes is None:
        raise PromError("nodes unavailable")
    desired = {m.get("deployment", ""): v for m, v in _vector(prom.query(Q_DEPLOY_SPEC.format(ns=namespace)))}
    available = {
        m.get("deployment", ""): v for m, v in _vector(prom.query(Q_DEPLOY_AVAILABLE.format(ns=namespace)))
    }
    placement = _vector(prom.query(Q_POD_PLACEMENT.format(ns=namespace)))
    owners = {
        m.get("replicaset", ""): m.get("owner_name", "")
        for m, _ in _vector(prom.query(Q_REPLICASET_OWNER.format(ns=namespace)))
    }
    desired.pop("", None)

    topology_nodes = [
        schemas.TopologyNode(
            id=f"node:{node.name}",
            kind="node",
            name=node.name,
            status="critical" if not node.ready else "degraded" if node.pressure else "healthy",
        )
        for node in nodes
    ] + [
        schemas.TopologyNode(
            id=f"workload:{name}",
            kind="workload",
            name=name,
            status=_workload_status(desired[name], available.get(name, 0.0)),  # type: ignore[arg-type]
        )
        for name in sorted(desired)
    ]

    known_nodes = {node.name for node in nodes}
    edges: set[tuple[str, str]] = set()
    for metric, _ in placement:
        node = metric.get("node", "")
        deployment = owners.get(metric.get("created_by_name", ""), "")
        # Only where a pod really runs, on a node we know, for a workload we show.
        if node in known_nodes and deployment in desired:
            edges.add((f"node:{node}", f"workload:{deployment}"))
    return schemas.Topology(
        nodes=topology_nodes,
        edges=[schemas.TopologyEdge(source=s, target=t) for s, t in sorted(edges)],
    )


def build_infrastructure(
    prom: PrometheusLike,
    *,
    namespace: str,
    cluster_name: str | None,
    now: datetime.datetime,
) -> schemas.InfrastructureHealth:
    unavailable: list[str] = []
    nodes = _part("nodes", lambda: _read_nodes(prom), unavailable)
    kube = _part("kube", lambda: _read_kube(prom, nodes), unavailable)
    topology = _part("topology", lambda: _read_topology(prom, nodes, namespace), unavailable)
    return schemas.InfrastructureHealth(
        as_of=now,
        namespace=namespace,
        cluster_name=cluster_name or None,
        nodes=nodes,
        kube=kube,
        topology=topology,
        unavailable=unavailable,
    )


# --- /api/v1/metrics/resources -------------------------------------------------------------


def _utc(timestamp: float) -> datetime.datetime:
    return datetime.datetime.fromtimestamp(timestamp, datetime.UTC)


def _node_names(prom: PrometheusLike) -> dict[str, str]:
    """instance (ip:port) -> node name. If this fails the metrics still show, under the instance."""
    try:
        return {
            metric["instance"]: metric["nodename"]
            for metric, _ in _vector(prom.query(Q_NODE_NAMES))
            if metric.get("instance") and metric.get("nodename")
        }
    except (httpx.HTTPError, PromError):
        return {}


def _read_node_series(
    prom: PrometheusLike,
    query: str,
    names: dict[str, str],
    start: datetime.datetime,
    end: datetime.datetime,
    step: str,
) -> schemas.NodeSeries:
    by_time: dict[float, dict[str, float]] = defaultdict(dict)
    seen: set[str] = set()
    for metric, points in _matrix(prom.query_range(query, start, end, step)):
        instance = metric.get("instance")
        if not instance:
            continue
        node = names.get(instance, instance)
        seen.add(node)
        for timestamp, value in points:
            by_time[timestamp][node] = round(min(100.0, max(0.0, value)), 1)
    if not by_time:
        raise PromError("no data")
    return schemas.NodeSeries(
        nodes=sorted(seen),
        points=[schemas.ValuePoint(t=_utc(ts), values=by_time[ts]) for ts in sorted(by_time)],
    )


def _read_one_series(
    prom: PrometheusLike, query: str, start: datetime.datetime, end: datetime.datetime, step: str
) -> dict[float, float]:
    series = _matrix(prom.query_range(query, start, end, step))
    if not series:
        raise PromError("no data")
    return dict(series[0][1])


def _read_network(
    prom: PrometheusLike, start: datetime.datetime, end: datetime.datetime, step: str
) -> list[schemas.NetworkPoint]:
    rx = _read_one_series(prom, Q_NET_RX_BYTES, start, end, step)
    tx = _read_one_series(prom, Q_NET_TX_BYTES, start, end, step)
    errors = _read_one_series(prom, Q_NET_ERRORS, start, end, step)
    shared = sorted(set(rx) & set(tx) & set(errors))
    if not shared:
        raise PromError("no data")
    return [
        schemas.NetworkPoint(
            t=_utc(ts),
            rx_mb_s=round(rx[ts] / 1e6, 3),
            tx_mb_s=round(tx[ts] / 1e6, 3),
            errors_per_s=round(errors[ts], 3),
        )
        for ts in shared
    ]


def build_resource_metrics(
    prom: PrometheusLike, *, minutes: int, now: datetime.datetime
) -> schemas.ResourceMetrics:
    step_seconds = max(15, minutes)  # about 60 points whatever the window
    step = f"{step_seconds}s"
    start = now - datetime.timedelta(minutes=minutes)
    names = _node_names(prom)
    unavailable: list[str] = []
    cpu = _part("cpu", lambda: _read_node_series(prom, Q_CPU_PERCENT, names, start, now, step), unavailable)
    memory = _part(
        "memory", lambda: _read_node_series(prom, Q_MEMORY_PERCENT, names, start, now, step), unavailable
    )
    network = _part("network", lambda: _read_network(prom, start, now, step), unavailable)
    return schemas.ResourceMetrics(
        as_of=now,
        minutes=minutes,
        step_seconds=step_seconds,
        cpu=cpu,
        memory=memory,
        network=network,
        unavailable=unavailable,
    )
