"""Live cluster health, and links into the tools that show more.

The first question on an incident is "is anything broken right now",
and answering it should not require knowing which of four consoles to
open. This gathers the state a responder needs on one screen, and
builds deep links that carry them onward with the context already
applied -- the affected pod, the incident's own time window -- rather
than dropping them on a blank dashboard to reconstruct it by hand.

Grafana and Chaos Mesh stay separate tools. Embedding them would mean
opening up Grafana's auth and threading iframes through port-forwards
to get a worse version of a console that already works. A link that
lands on the right query is the same one click.
"""
from __future__ import annotations

import datetime
import json
import urllib.parse
from typing import Any

GRAFANA_BASE = "http://localhost:3000"
CHAOS_BASE = "http://localhost:2333"

# Pinned in the kube-prometheus-stack values so these links stay valid.
# A generated uid would 404 silently after any reprovision.
PROMETHEUS_UID = "prometheus"
LOKI_UID = "loki"
TEMPO_UID = "tempo"


def _explore_url(
    datasource_uid: str,
    datasource_type: str,
    query: dict[str, Any],
    start: datetime.datetime,
    end: datetime.datetime,
) -> str:
    """A Grafana Explore link already scoped to one query and window."""
    pane = {
        "incidentgpt": {
            "datasource": datasource_uid,
            "queries": [
                {
                    "refId": "A",
                    "datasource": {"type": datasource_type, "uid": datasource_uid},
                    **query,
                }
            ],
            "range": {
                "from": str(int(start.timestamp() * 1000)),
                "to": str(int(end.timestamp() * 1000)),
            },
        }
    }
    params = urllib.parse.urlencode(
        {"schemaVersion": 1, "orgId": 1, "panes": json.dumps(pane, separators=(",", ":"))}
    )
    return f"{GRAFANA_BASE}/explore?{params}"


def _window(
    detected_at: datetime.datetime, before_minutes: int = 10, after_minutes: int = 5
) -> tuple[datetime.datetime, datetime.datetime]:
    """The same shape of window the evidence was built from, so a link
    shows what the diagnosis actually looked at."""
    return (
        detected_at - datetime.timedelta(minutes=before_minutes),
        detected_at + datetime.timedelta(minutes=after_minutes),
    )


def grafana_logs_url(namespace: str, pods: list[str], detected_at: datetime.datetime) -> str:
    selector = "|".join(pods) if pods else ".+"
    start, end = _window(detected_at)
    return _explore_url(
        LOKI_UID,
        "loki",
        {"expr": f'{{namespace="{namespace}", pod=~"{selector}"}}', "queryType": "range"},
        start,
        end,
    )


def grafana_metrics_url(namespace: str, pods: list[str], detected_at: datetime.datetime) -> str:
    selector = "|".join(pods) if pods else ".+"
    start, end = _window(detected_at)
    expr = (
        f'container_memory_working_set_bytes{{namespace="{namespace}", '
        f'pod=~"{selector}", container!=""}}'
    )
    return _explore_url(PROMETHEUS_UID, "prometheus", {"expr": expr, "range": True}, start, end)


def tempo_search_url(service: str, detected_at: datetime.datetime) -> str:
    start, end = _window(detected_at)
    return _explore_url(
        TEMPO_UID,
        "tempo",
        {"queryType": "traceqlSearch", "query": f'{{resource.service.name="{service}"}}'},
        start,
        end,
    )


# --- live health -----------------------------------------------------

_HEALTH_QUERIES = {
    "requests_per_second": 'sum by (job) (rate(http_requests_total{{namespace="{ns}"}}[2m]))',
    "error_ratio": (
        'sum by (job) (rate(http_requests_total{{namespace="{ns}", status=~"5.."}}[2m])) '
        '/ clamp_min(sum by (job) (rate(http_requests_total{{namespace="{ns}"}}[2m])), 0.001)'
    ),
    "p95_seconds": (
        "histogram_quantile(0.95, sum by (job, le) (rate("
        'http_request_duration_seconds_bucket{{namespace="{ns}", handler!="/metrics", '
        'handler!="/health"}}[2m])))'
    ),
}

# Utilisation is grouped by `container`, not `job`.
#
# cAdvisor exposes these against job="kubelet" and kube-state-metrics
# against job="kube-state-metrics", so grouping by job collapses every
# service into one row and the join finds nothing -- which renders as a
# confident 0% rather than as an error. The container name is the
# per-service label both sides actually share.
_UTILISATION_QUERIES = {
    "cpu_ratio": (
        'sum by (container) (rate(container_cpu_usage_seconds_total{{namespace="{ns}", '
        'container!="", container!="POD"}}[2m])) / clamp_min(sum by (container) ('
        'kube_pod_container_resource_limits{{namespace="{ns}", resource="cpu", '
        'container!=""}}), 0.001)'
    ),
    "memory_ratio": (
        'sum by (container) (container_memory_working_set_bytes{{namespace="{ns}", '
        'container!="", container!="POD"}}) / clamp_min(sum by (container) ('
        'kube_pod_container_resource_limits{{namespace="{ns}", resource="memory", '
        'container!=""}}), 0.001)'
    ),
}


def _instant(prometheus: Any, query: str, label: str = "job") -> dict[str, float]:
    """Instant query collapsed to {job: value}.

    Utilisation is summed per job before dividing, so a service with
    several replicas reports its aggregate rather than one replica's.
    """
    try:
        payload = prometheus.query(query)
    except Exception:
        return {}
    out: dict[str, float] = {}
    for series in (payload or {}).get("data", {}).get("result", []):
        job = series.get("metric", {}).get(label)
        value = series.get("value")
        if not job or not value or len(value) < 2:
            continue
        try:
            out[job] = float(value[1])
        except (TypeError, ValueError):
            continue
    return out


def service_health(prometheus: Any, namespace: str) -> dict[str, dict[str, float]]:
    """Per-service request rate, error ratio, p95 latency and utilisation."""
    collected: dict[str, dict[str, float]] = {}
    for name, template in _HEALTH_QUERIES.items():
        for job, value in _instant(prometheus, template.format(ns=namespace)).items():
            collected.setdefault(job, {})[name] = value
    for name, template in _UTILISATION_QUERIES.items():
        for container, value in _instant(
            prometheus, template.format(ns=namespace), label="container"
        ).items():
            collected.setdefault(container, {})[name] = value
    return collected


def latency_trend(prometheus: Any, namespace: str, minutes: int = 30) -> dict[str, list[float]]:
    """A short series per service, for a sparkline.

    One current number cannot distinguish "recovering" from "about to
    get worse", and those call for opposite actions.
    """
    end = datetime.datetime.now(datetime.timezone.utc)
    start = end - datetime.timedelta(minutes=minutes)
    query = _HEALTH_QUERIES["p95_seconds"].format(ns=namespace)
    try:
        payload = prometheus.query_range(query, start, end, step="60s")
    except Exception:
        return {}
    trends: dict[str, list[float]] = {}
    for series in (payload or {}).get("data", {}).get("result", []):
        job = series.get("metric", {}).get("job")
        if not job:
            continue
        points = []
        for _timestamp, raw in series.get("values", []):
            try:
                points.append(float(raw))
            except (TypeError, ValueError):
                continue
        if points:
            trends[job] = points
    return trends


def active_alerts(prometheus: Any, namespace: str) -> list[dict[str, str]]:
    try:
        payload = prometheus.query(f'ALERTS{{namespace="{namespace}", alertstate="firing"}}')
    except Exception:
        return []
    alerts = []
    for series in (payload or {}).get("data", {}).get("result", []):
        labels = series.get("metric", {})
        alerts.append(
            {
                "name": labels.get("alertname", "unknown"),
                "job": labels.get("job") or labels.get("pod") or "-",
                "family": labels.get("failure_family", "-"),
                "severity": labels.get("severity", "-"),
            }
        )
    return alerts


def workload_status(core_v1: Any, namespace: str) -> list[dict[str, Any]]:
    """Pod readiness and restarts, straight from the API server.

    Deliberately not derived from metrics: a pod that cannot start
    produces no metrics at all, and that is exactly the case a health
    view must not render as silence.
    """
    try:
        pods = core_v1.list_namespaced_pod(namespace).items
    except Exception:
        return []

    rows = []
    for pod in pods:
        statuses = (pod.status.container_statuses if pod.status else None) or []
        restarts = sum(status.restart_count or 0 for status in statuses)
        ready = bool(statuses) and all(status.ready for status in statuses)
        waiting = next(
            (
                status.state.waiting.reason
                for status in statuses
                if status.state and status.state.waiting and status.state.waiting.reason
            ),
            None,
        )
        rows.append(
            {
                "name": pod.metadata.name,
                "app": (pod.metadata.labels or {}).get("app", "-"),
                "phase": pod.status.phase if pod.status else "Unknown",
                "ready": ready,
                "restarts": restarts,
                "reason": waiting,
            }
        )
    return sorted(rows, key=lambda row: (row["ready"], row["name"]))


def node_status(core_v1: Any) -> list[dict[str, Any]]:
    try:
        nodes = core_v1.list_node().items
    except Exception:
        return []
    rows = []
    for node in nodes:
        conditions = {c.type: c.status for c in (node.status.conditions or [])}
        rows.append({"name": node.metadata.name, "ready": conditions.get("Ready") == "True"})
    return rows
