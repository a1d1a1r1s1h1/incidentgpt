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

from incidentgpt import diagnosis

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


# Network is reported per-pod, not per-container -- the sandbox owns
# the network namespace, so cAdvisor's container_network_* metrics
# carry no meaningful container label the way cpu/memory do. Summed
# across the whole namespace rather than split by service: bandwidth
# is the one figure here that is naturally a whole-namespace quantity
# (an aggregate KPI), not a per-service health signal.
_NETWORK_BANDWIDTH_QUERY = (
    'sum(rate(container_network_receive_bytes_total{{namespace="{ns}"}}[2m])) '
    '+ sum(rate(container_network_transmit_bytes_total{{namespace="{ns}"}}[2m]))'
)


def network_bandwidth_bps(prometheus: Any, namespace: str) -> float:
    """Combined receive+transmit bytes/sec across the namespace. 0.0 on
    an outage, the same "no data is legible, a fabricated number is
    not" rule service_health already follows -- never distinguishable
    from a genuinely idle network, which is why the caller pairs this
    with the same alerting/health signals rather than trusting 0 alone."""
    try:
        payload = prometheus.query(_NETWORK_BANDWIDTH_QUERY.format(ns=namespace))
    except Exception:
        return 0.0
    for series in (payload or {}).get("data", {}).get("result", []):
        value = series.get("value")
        if value and len(value) >= 2:
            try:
                return float(value[1])
            except (TypeError, ValueError):
                return 0.0
    return 0.0


def network_bandwidth_trend(prometheus: Any, namespace: str, minutes: int = 10) -> list[float]:
    end = datetime.datetime.now(datetime.timezone.utc)
    start = end - datetime.timedelta(minutes=minutes)
    try:
        payload = prometheus.query_range(
            _NETWORK_BANDWIDTH_QUERY.format(ns=namespace), start, end, step="30s"
        )
    except Exception:
        return []
    for series in (payload or {}).get("data", {}).get("result", []):
        points = []
        for _timestamp, raw in series.get("values", []):
            try:
                points.append(float(raw))
            except (TypeError, ValueError):
                continue
        if points:
            return points
    return []


def format_age(created_at: datetime.datetime | None) -> str:
    """Age at the precision a responder cares about.

    "restarted 45s ago" and "up for 2d" answer different questions, and
    a full timestamp answers neither without arithmetic.
    """
    if created_at is None:
        return "-"
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=datetime.timezone.utc)
    seconds = (datetime.datetime.now(datetime.timezone.utc) - created_at).total_seconds()
    if seconds < 60:
        return f"{int(seconds)}s"
    if seconds < 3600:
        return f"{int(seconds // 60)}m"
    if seconds < 86400:
        return f"{int(seconds // 3600)}h"
    return f"{int(seconds // 86400)}d"


def workload_status(core_v1: Any, namespace: str) -> list[dict[str, Any]]:
    """Pod readiness, restarts, node and age, straight from the API.

    Deliberately not derived from metrics: a pod that cannot start
    produces no metrics at all, and that is exactly the case a health
    view must not render as silence.

    A failed query raises rather than returning an empty list.
    Swallowing it renders "no pods found", which tells the responder the
    opposite of what happened -- that the namespace is empty, rather
    than that we could not see into it.
    """
    pods = core_v1.list_namespaced_pod(namespace).items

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
                "node": (pod.spec.node_name if pod.spec else None) or "-",
                "age": format_age(getattr(pod.metadata, "creation_timestamp", None)),
            }
        )
    return sorted(rows, key=lambda row: (row["ready"], row["name"]))


def node_status(core_v1: Any) -> list[dict[str, Any]]:
    """Node readiness.

    Raises rather than returning an empty list, for the same reason
    workload_status does. A swallowed 403 rendered as "0/0 nodes ready"
    -- a cluster with no nodes, which is not a state that can exist, and
    which reads as a catastrophe rather than as a missing permission.
    """
    nodes = core_v1.list_node().items
    rows = []
    for node in nodes:
        conditions = {c.type: c.status for c in (node.status.conditions or [])}
        rows.append({"name": node.metadata.name, "ready": conditions.get("Ready") == "True"})
    return rows


# --- what the console decides ----------------------------------------

# Alerts the monitoring stack raises about itself. Watchdog fires
# permanently by design to prove the pipeline is alive, and
# InfoInhibitor exists only to suppress other alerts. Neither describes
# anything a responder can act on -- and InfoInhibitor has already
# opened a real incident against a workload that was entirely healthy.
INFRASTRUCTURE_ALERTS = frozenset({"InfoInhibitor", "Watchdog"})

# Workloads that exist to exercise the system rather than serve it.
# Counting the load generator among healthy services inflates a number
# that is supposed to mean "how much of the application is working".
INFRASTRUCTURE_SERVICES = frozenset({"loadgen"})

# Utilisation this close to a limit is worth surfacing before anything
# fails, because the failure it precedes is abrupt.
MEMORY_WARNING = 0.90
CPU_WARNING = 0.90
LATENCY_WARNING_SECONDS = 0.5
ERROR_DEGRADED = 0.05
ERROR_CRITICAL = 0.20

# How far apart two signals for the same workload and failure family
# must be before they are separate incidents rather than repeats of one.
# Matches the Context Builder's lookback: inside that window they are
# reasoning over the same evidence.
DEDUPE_WINDOW = datetime.timedelta(minutes=10)


def is_actionable_alert(alert: dict[str, Any]) -> bool:
    """Whether an alert describes something a responder can act on."""
    if alert.get("name") in INFRASTRUCTURE_ALERTS:
        return False
    # Every rule this project defines carries a failure_family; foreign
    # alerts do not, and the Detector has nothing to fingerprint them by.
    family = alert.get("family")
    return bool(family) and family != "-"


def actionable_alerts(alerts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [alert for alert in alerts if is_actionable_alert(alert)]


def is_infrastructure_service(name: str) -> bool:
    return name in INFRASTRUCTURE_SERVICES


def service_state(name: str, metrics: dict[str, float], alerts: list[dict[str, Any]]) -> str:
    """One service's state from its own alerts and its own telemetry.

    Scoped to this service deliberately: a cluster-wide banner tells a
    responder that something is wrong, and this tells them where.
    """
    for alert in actionable_alerts(alerts):
        if alert.get("job") == name:
            return "degraded"

    if metrics.get("error_ratio", 0.0) > ERROR_DEGRADED:
        return "degraded"
    if metrics.get("memory_ratio", 0.0) > MEMORY_WARNING:
        return "warning"
    if metrics.get("cpu_ratio", 0.0) > CPU_WARNING:
        return "warning"
    if metrics.get("p95_seconds", 0.0) > LATENCY_WARNING_SECONDS:
        return "warning"
    return "ok"


def service_totals(
    services: dict[str, dict[str, float]], alerts: list[dict[str, Any]]
) -> tuple[int, int]:
    """(healthy, total) across application services only."""
    application = {
        name: metrics
        for name, metrics in services.items()
        if not is_infrastructure_service(name)
    }
    healthy = sum(
        1 for name, metrics in application.items() if service_state(name, metrics, alerts) == "ok"
    )
    return healthy, len(application)


def namespace_utilization(services: dict[str, dict[str, float]]) -> tuple[float, float]:
    """(avg cpu_ratio, avg memory_ratio) across application services.

    An average, not a sum: each service's ratio is already relative to
    its own limit, so summing them would answer "how many limits'
    worth of CPU in total" -- a number with no natural ceiling and no
    obvious meaning -- rather than "how loaded is the application".
    """
    application = {
        name: metrics for name, metrics in services.items() if not is_infrastructure_service(name)
    }
    if not application:
        return (0.0, 0.0)
    cpu = sum(metrics.get("cpu_ratio", 0.0) for metrics in application.values()) / len(application)
    memory = sum(metrics.get("memory_ratio", 0.0) for metrics in application.values()) / len(application)
    return (cpu, memory)


def average_response_seconds(services: dict[str, dict[str, float]]) -> float:
    application = {
        name: metrics for name, metrics in services.items() if not is_infrastructure_service(name)
    }
    if not application:
        return 0.0
    return sum(metrics.get("p95_seconds", 0.0) for metrics in application.values()) / len(application)


def restarting_pods_count(pods: list[dict[str, Any]]) -> int:
    return sum(1 for pod in pods if (pod.get("restarts") or 0) > 0)


def overall_state(
    services: dict[str, dict[str, float]],
    pods: list[dict[str, Any]],
    nodes: list[dict[str, Any]],
    alerts: list[dict[str, Any]],
) -> str:
    """HEALTHY, DEGRADED or CRITICAL for the whole namespace.

    CRITICAL is reserved for something being down: a pod or node not
    ready, or errors reaching users at a rate nobody would tolerate.
    DEGRADED means it still works and something is wrong with it.

    Telemetry is judged directly rather than only through alerts,
    because the alert rules average over two minutes and then hold for
    thirty seconds. A console that stays green for that long while
    two-fifths of requests fail is not a triage tool.
    """
    if any(not pod.get("ready") for pod in pods):
        return "CRITICAL"
    if any(not node.get("ready") for node in nodes):
        return "CRITICAL"

    application = {
        name: metrics
        for name, metrics in services.items()
        if not is_infrastructure_service(name)
    }
    if any(metrics.get("error_ratio", 0.0) >= ERROR_CRITICAL for metrics in application.values()):
        return "CRITICAL"

    if actionable_alerts(alerts):
        return "DEGRADED"
    if any(
        service_state(name, metrics, alerts) != "ok" for name, metrics in application.items()
    ):
        return "DEGRADED"
    return "HEALTHY"


# Stages in the order the pipeline reaches them, so the console can show
# progress rather than only a terminal state.
PIPELINE_STAGES = (
    "DETECTED",
    "CONTEXT BUILDING",
    "CORRELATING",
    "DIAGNOSING",
    "AWAITING APPROVAL",
    "REMEDIATING",
    "VERIFYING",
)


def pipeline_stage(incident: dict[str, Any]) -> str:
    """How far this incident has travelled through the pipeline.

    Derived from what the record actually contains rather than from a
    status column, so a stage can never claim work that did not happen.
    The later stages are real now (Phase 12): they simply do not occur
    for every incident, since most categories never reach an
    actionable plan and most plans never get approved.
    """
    status = (incident.get("status") or "").lower()
    # Checked before remediation_plan below, which otherwise stays
    # truthy forever once a plan is ever computed -- without these, a
    # rejected or already-resolved incident would keep reporting
    # AWAITING APPROVAL, which is a different claim than what actually
    # happened.
    if status == "verified":
        return "VERIFIED"
    if status == "verification_failed":
        return "VERIFICATION FAILED"
    if status in {"remediated", "verifying"}:
        return "VERIFYING"
    if status == "remediating":
        return "REMEDIATING"
    if status == "remediation_failed":
        return "REMEDIATION FAILED"
    if status == "rejected":
        return "REMEDIATION REJECTED"

    if incident.get("remediation_plan"):
        return "AWAITING APPROVAL"
    if incident.get("diagnosis"):
        return "DIAGNOSING"

    if incident.get("correlation_result"):
        # Converged: later ticks stopped changing the ranking. Before
        # that it is still correlating on evidence that keeps arriving.
        if (incident.get("enrichment_ticks") or 0) >= 4:
            return "DIAGNOSING"
        return "CORRELATING"

    if incident.get("evidence_summary"):
        return "CONTEXT BUILDING"
    return "DETECTED"


def with_effective_diagnosis(
    rows: list[dict[str, Any]], *, mode: str | None = None
) -> list[dict[str, Any]]:
    """List rows with the diagnosis the incident actually has (ADR-010).

    A list row carries the rules' conclusion (`rules_category`, `decision`) and the AI's record
    (`ai_diagnosis`); this sets `diagnosis` to the effective category (None for an abstention or a
    cause outside the catalogue) and adds `diagnosis_state`, `diagnosis_source` and `diagnosis_label`,
    so every card and count reads the same answer. New rows; the input is not changed."""
    out = []
    for row in rows:
        eff = diagnosis.from_row(row, mode=mode)
        out.append(
            {
                **row,
                "diagnosis": eff.category,
                "diagnosis_state": eff.state,
                "diagnosis_source": eff.source,
                "diagnosis_label": eff.label,
                # The model's own confidence, only when the model made the diagnosis; never the rules' score.
                "reasoning_confidence": (
                    eff.confidence if eff.source == "ai" else row.get("reasoning_confidence")
                ),
            }
        )
    return out


def _family(fingerprint: str | None) -> str:
    # namespace:workload:failure_family:time_bucket
    parts = (fingerprint or "").split(":")
    return parts[2] if len(parts) > 2 else ""


def deduplicate_incidents(incidents: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Collapse repeated signals for one underlying incident.

    A single fault opens several: an OOM surfaces as both
    memory_exhaustion and pod_crash_loop, Alertmanager re-sends on its
    repeat interval, and each lands in a different time bucket so each
    gets its own fingerprint. Shown as separate cards, one problem looks
    like a pile of them.

    Grouped by workload and failure family within the lookback window,
    since two signals that close together are reasoning over the same
    evidence. The same workload failing the same way hours later is a
    genuinely new incident and stays separate.

    The strongest-scoring member represents the group, so the card
    carries the diagnosis that actually converged rather than whichever
    signal happened to arrive first.
    """

    def _score(item: dict[str, Any]) -> float:
        try:
            return float(item.get("top_score") or 0.0)
        except (TypeError, ValueError):
            return 0.0

    ordered = sorted(incidents, key=lambda item: item["detected_at"], reverse=True)
    groups: list[dict[str, Any]] = []

    for incident in ordered:
        key = (incident.get("workload"), _family(incident.get("fingerprint")))
        for group in groups:
            if group["_key"] != key:
                continue
            if abs(group["_anchor"] - incident["detected_at"]) > DEDUPE_WINDOW:
                continue
            group["members"].append(incident)
            break
        else:
            groups.append(
                {"_key": key, "_anchor": incident["detected_at"], "members": [incident]}
            )

    collapsed = []
    for group in groups:
        strongest = max(group["members"], key=_score)
        entry = dict(strongest)
        entry["signal_count"] = len(group["members"])
        entry["signal_ids"] = [member["incident_id"] for member in group["members"]]
        entry["first_seen"] = min(member["detected_at"] for member in group["members"])
        collapsed.append(entry)
    return collapsed


# How recently an incident must have been detected to count as
# happening now. Verification (Phase 12) closes an incident once a
# human has acted on it, but plenty never reach that -- an abstained
# incident, or one nobody has approved yet, stays `open` indefinitely.
# Without a bound the console would present every incident it has ever
# seen as current.
ACTIVE_WINDOW = datetime.timedelta(minutes=30)

# Statuses that mean the pipeline reached an end state for this
# incident, whatever that end was.
TERMINAL_STATUSES = frozenset({"verified", "resolved", "closed", "remediated", "rejected"})


def partition_incidents(
    incidents: list[dict[str, Any]], now: datetime.datetime | None = None
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split into (active, past), newest first.

    An incident that merely got old is flagged `aged_out` rather than
    being presented as resolved. Nothing has verified it was fixed --
    the pipeline has no stage that could -- and a console implying
    otherwise would be claiming an outcome nobody established.
    """
    now = now or datetime.datetime.now(datetime.timezone.utc)
    ordered = sorted(incidents, key=lambda item: item["detected_at"], reverse=True)

    active: list[dict[str, Any]] = []
    past: list[dict[str, Any]] = []
    for incident in ordered:
        status = (incident.get("status") or "open").lower()
        if status in TERMINAL_STATUSES:
            past.append({**incident, "aged_out": False})
        elif now - incident["detected_at"] <= ACTIVE_WINDOW:
            active.append(incident)
        else:
            past.append({**incident, "aged_out": True})
    return active, past


# --- recent activity ---------------------------------------------------

# Only the event types worth a responder's glance on a global feed --
# "context_built" and every intermediate "correlated" tick fire far too
# often per incident to belong in a summary of recent activity, so they
# are deliberately absent rather than shown at that volume.
ACTIVITY_LABELS: dict[str, str] = {
    "detected": "Incident detected",
    "approved": "Remediation approved",
    "rejected": "Remediation rejected",
    "remediation_executed": "Remediation executed",
    "deployment_change": "Deployment change",
}


def format_activity(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Plain-language labels for the activity feed.

    "verified" is the one event type whose label depends on its own
    payload rather than a fixed string -- a recovered incident and a
    failed one are different news, not the same event worded the same
    way. An event type this function does not recognise falls back to
    its raw kind rather than disappearing from the feed or raising --
    a future event type showing up unlabelled is a prompt to add a
    label, not a reason to hide that anything happened at all.
    """
    formatted = []
    for row in rows:
        kind = str(row.get("kind") or "")
        if kind == "verified":
            label = (
                "Recovery verified"
                if (row.get("payload") or {}).get("remediation_verified")
                else "Verification failed"
            )
        else:
            label = ACTIVITY_LABELS.get(kind, kind)
        formatted.append({"at": row.get("at"), "label": label, "workload": row.get("workload")})
    return formatted


# One aggregate line per metric, not a per-service breakdown -- the
# per-service utilisation cards already exist; this is the dashboard's
# single "how loaded is the application, over time" chart.
# container!="loadgen" is included directly in the query (rather than
# filtering the result afterwards) so the average itself is computed
# only over application containers, matching namespace_utilization()'s
# own exclusion.
_NAMESPACE_TREND_QUERIES = {
    "cpu": (
        'avg(sum by (container) (rate(container_cpu_usage_seconds_total{{namespace="{ns}", '
        'container!="", container!="POD", container!="loadgen"}}[2m])) / clamp_min('
        'sum by (container) (kube_pod_container_resource_limits{{namespace="{ns}", '
        'resource="cpu", container!=""}}), 0.001))'
    ),
    "memory": (
        'avg(sum by (container) (container_memory_working_set_bytes{{namespace="{ns}", '
        'container!="", container!="POD", container!="loadgen"}}) / clamp_min('
        'sum by (container) (kube_pod_container_resource_limits{{namespace="{ns}", '
        'resource="memory", container!=""}}), 0.001))'
    ),
}


def _range_series(prometheus: Any, query: str) -> list[float]:
    try:
        payload = prometheus.query_range(
            query,
            datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=10),
            datetime.datetime.now(datetime.timezone.utc),
            step="30s",
        )
    except Exception:
        return []
    for series in (payload or {}).get("data", {}).get("result", []):
        points = []
        for _timestamp, raw in series.get("values", []):
            try:
                points.append(float(raw))
            except (TypeError, ValueError):
                continue
        if points:
            return points
    return []


def namespace_utilization_trend(prometheus: Any, namespace: str) -> tuple[list[float], list[float]]:
    """(cpu series, memory series) -- empty lists, not fabricated
    zeros, on an outage."""
    cpu = _range_series(prometheus, _NAMESPACE_TREND_QUERIES["cpu"].format(ns=namespace))
    memory = _range_series(prometheus, _NAMESPACE_TREND_QUERIES["memory"].format(ns=namespace))
    return (cpu, memory)
