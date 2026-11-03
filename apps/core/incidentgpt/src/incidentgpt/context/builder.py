"""Context Builder: gathers raw evidence for an incident's scope and
time window, then extracts the structured evidence summary.

Incremental by design: the first build runs immediately at detection
over a short lookback so diagnosis can start fast, and later
enrichment ticks re-run the same build with the window extended to
"now", updating the summary as more telemetry lands. The lookback
start stays anchored to detection so every tick still carries the
pre-incident baseline the delta features compare against.

Each telemetry source is fetched independently and a source that fails
degrades to empty rather than failing the whole build -- these are
external systems that can be transiently unavailable, and a partial
evidence summary is still worth having.
"""
from __future__ import annotations

import datetime
import logging
from collections.abc import Collection
from dataclasses import dataclass
from typing import Any

import psycopg

from incidentgpt.context import evidence, repository
from incidentgpt.context.clients import LokiClient, PrometheusClient, TempoClient
from incidentgpt.context.schemas import RawEvidence

logger = logging.getLogger(__name__)

LOOKBACK = datetime.timedelta(minutes=10)
# Per half of the window, not per window: the baseline and incident
# sides are searched separately so both sides of every trace delta
# are actually sampled.
MAX_TRACES_PER_HALF = 20


@dataclass
class ContextClients:
    prometheus: PrometheusClient
    loki: LokiClient
    tempo: TempoClient
    k8s_core: Any


def _pods_for_service(k8s_core: Any, namespace: str, service_name: str) -> set[str]:
    service = k8s_core.read_namespaced_service(service_name, namespace)
    selector = (service.spec.selector or {}) if service.spec else {}
    if not selector:
        return set()
    label_selector = ",".join(f"{key}={value}" for key, value in sorted(selector.items()))
    pods = k8s_core.list_namespaced_pod(namespace, label_selector=label_selector)
    return {pod.metadata.name for pod in pods.items}


def _resolve_quietly(k8s_core: Any, namespace: str, service_name: str) -> set[str]:
    try:
        return _pods_for_service(k8s_core, namespace, service_name)
    except Exception:
        logger.warning("could not resolve pods for service %s/%s", namespace, service_name)
        return set()


def resolve_scoped_pods(k8s_core: Any, namespace: str, scope: dict[str, Any]) -> dict[str, set[str]]:
    """Expands the scope's service names into the pods currently behind
    them, keeping downstream pods separately identifiable so the
    dependency-error-correlation feature can tell "our pod broke" from
    "our dependency broke"."""
    own: set[str] = set()
    upstream: set[str] = set()
    downstream: set[str] = set()

    for service_name in scope.get("services") or []:
        own |= _resolve_quietly(k8s_core, namespace, service_name)
    for service_name in scope.get("upstream_services") or []:
        upstream |= _resolve_quietly(k8s_core, namespace, service_name)
    for service_name in scope.get("downstream_services") or []:
        downstream |= _resolve_quietly(k8s_core, namespace, service_name)

    triggering_pod = scope.get("pod")
    if triggering_pod:
        own.add(triggering_pod)

    return {
        "own": own,
        "upstream": upstream,
        "downstream": downstream,
        "all": own | upstream | downstream,
    }


_RE2_METACHARACTERS = frozenset(r"\.+*?()|[]{}^$")


def escape_re2(value: str) -> str:
    """Python's re.escape() escapes '-' as '\\-', which RE2 -- the
    engine behind both Prometheus and Loki label matchers -- rejects as
    an invalid escape. Pod names are full of hyphens, so using
    re.escape() here 400s every metrics and logs query. Escape only the
    metacharacters RE2 actually recognizes."""
    return "".join("\\" + character if character in _RE2_METACHARACTERS else character for character in value)


def _pod_regex(pods: set[str]) -> str:
    return "|".join(escape_re2(pod) for pod in sorted(pods))


def prometheus_queries(namespace: str, pods: set[str]) -> dict[str, str]:
    pod_selector = _pod_regex(pods)
    base = f'namespace="{namespace}", pod=~"{pod_selector}", container!="", container!="POD"'
    limits = f'namespace="{namespace}", pod=~"{pod_selector}", container!=""'
    return {
        # cAdvisor doesn't expose container_spec_memory_limit_bytes on
        # this cluster, so limits come from kube-state-metrics -- the
        # same join the memory alert rule uses.
        "memory_ratio": (
            f"container_memory_working_set_bytes{{{base}}}"
            f" / on(namespace, pod, container) "
            f'kube_pod_container_resource_limits{{{limits}, resource="memory"}}'
        ),
        "cpu_throttled_pct": (
            f"rate(container_cpu_cfs_throttled_periods_total{{{limits}}}[1m])"
            f" / rate(container_cpu_cfs_periods_total{{{limits}}}[1m])"
        ),
        # container_cpu_usage_seconds_total carries an extra `cpu`
        # label, so the raw series are duplicated within each
        # (namespace, pod, container) group and Prometheus rejects the
        # join as many-to-many (422). Collapsing with sum by() first
        # gives exactly one series per group to join against.
        "cpu_usage_ratio": (
            f"sum by (namespace, pod, container) (rate(container_cpu_usage_seconds_total{{{base}}}[1m]))"
            f" / on(namespace, pod, container) "
            f'kube_pod_container_resource_limits{{{limits}, resource="cpu"}}'
        ),
    }


def loki_query(namespace: str, pods: set[str]) -> str:
    return f'{{namespace="{namespace}", pod=~"{_pod_regex(pods)}"}}'


def gather_raw_evidence(
    clients: ContextClients,
    conn: psycopg.Connection,
    namespace: str,
    scope: dict[str, Any],
    pods: dict[str, set[str]],
    detected_at: datetime.datetime,
    window_start: datetime.datetime,
    window_end: datetime.datetime,
) -> tuple[RawEvidence, dict[str, Any]]:
    raw = RawEvidence(topology=scope)
    pointers: dict[str, Any] = {
        "window": {"start": window_start.isoformat(), "end": window_end.isoformat()},
        "pods": sorted(pods["all"]),
    }

    queries = prometheus_queries(namespace, pods["all"]) if pods["all"] else {}
    for name, query in queries.items():
        try:
            raw.metrics[name] = clients.prometheus.query_range(query, window_start, window_end)
        except Exception:
            logger.exception("prometheus query %s failed", name)
    pointers["prometheus_queries"] = queries

    if pods["all"]:
        logql = loki_query(namespace, pods["all"])
        pointers["loki_query"] = logql
        try:
            raw.logs["demo"] = clients.loki.query_range(logql, window_start, window_end)
        except Exception:
            logger.exception("loki query failed")

    # Sample the two halves separately rather than taking one slice of
    # the whole window.
    #
    # Every trace feature is a before/after comparison split at
    # detected_at, and a single capped search gives no guarantee that
    # both halves are represented -- Tempo's ordering within a window
    # is not something to depend on. Under steady load a 12-minute
    # window holds several hundred traces, and the 20 sampled for one
    # latency incident landed entirely on the baseline side: both
    # p99_latency_delta and downstream_latency_share came back None on
    # an incident whose traces plainly showed the injected fault.
    # Querying each half explicitly makes the sample balanced by
    # construction instead of by luck.
    trace_ids: list[str] = []
    for label, (start, end) in (
        ("baseline", (window_start, detected_at)),
        ("incident", (detected_at, window_end)),
    ):
        if end <= start:
            continue
        try:
            found = clients.tempo.search_trace_ids(start, end, limit=MAX_TRACES_PER_HALF)
        except Exception:
            logger.exception("tempo %s search failed", label)
            continue
        for trace_id in found:
            if trace_id in trace_ids:
                continue
            try:
                raw.traces.append(
                    {"traceID": trace_id, "trace": clients.tempo.get_trace(trace_id)}
                )
            except Exception:
                logger.exception("tempo trace fetch failed for %s", trace_id)
                continue
            trace_ids.append(trace_id)
    pointers["trace_ids"] = trace_ids

    try:
        raw.k8s_resource_events = repository.fetch_k8s_resource_events(
            conn, namespace, pods["all"], window_start, window_end
        )
        pointers["k8s_event_ids"] = [row["id"] for row in raw.k8s_resource_events]
    except Exception:
        logger.exception("k8s_resource_events query failed")
        pointers["k8s_event_ids"] = []

    return raw, pointers


def build_context(
    clients: ContextClients,
    conn: psycopg.Connection,
    scope: dict[str, Any],
    detected_at: datetime.datetime,
    now: datetime.datetime | None = None,
    lookback: datetime.timedelta = LOOKBACK,
    exclude_pods: Collection[str] = (),
    end_of_window: bool = False,
) -> tuple[RawEvidence, dict[str, Any], dict[str, Any]]:
    """Returns (raw_evidence, evidence_summary, evidence_pointers).

    The window is `[detected_at - lookback, now]`. An incident needs its lead-up, hence the default. Verification
    passes `lookback=0` so the window starts at the fix: anything earlier is evidence about the fault, not
    about whether the fix worked.

    `exclude_pods` leaves pods out of the evidence. Verification names the pod the remediation removed: while it
    is being deleted the watcher records its dying updates, whose status still says `OOMKilled`. They describe
    its death, not a new kill, and would otherwise read as "not recovered" after every restart of that pod.

    `end_of_window` reads the throttled share where each pod ended up instead of its peak. Verification sets it:
    a replica added by the fix has a startup burst that is not the fault, and the question after a fix is
    whether the throttling stopped, not whether it was ever high.
    """
    namespace = scope.get("namespace") or "default"
    window_end = now or datetime.datetime.now(datetime.timezone.utc)
    if window_end < detected_at:
        window_end = detected_at
    window_start = detected_at - lookback

    pods = resolve_scoped_pods(clients.k8s_core, namespace, scope)
    if exclude_pods:
        gone = set(exclude_pods)
        pods = {group: names - gone for group, names in pods.items()}
    raw, pointers = gather_raw_evidence(
        clients, conn, namespace, scope, pods, detected_at, window_start, window_end
    )
    summary = evidence.build_evidence_summary(
        raw,
        detected_at,
        window_start,
        window_end,
        downstream_pods=pods["downstream"],
        workload=scope.get("deployment"),
        end_of_window=end_of_window,
    )
    return raw, summary, pointers
