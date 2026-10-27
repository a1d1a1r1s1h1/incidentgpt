"""The incident's own numbers for /api/v1/incidents/{id}/metrics, read from Prometheus.

Core already stores, with each incident, the Prometheus queries it ran to build the evidence (memory, CPU and
CPU throttling of the incident's pods). This runs those same queries again as a range, over the incident's
evidence window and a little around it, so the page can draw what the numbers did. For the two failures the
demo is built on it adds two read from kube-state-metrics for the incident's deployment: replicas unavailable
(a failed rollout) and container restarts (a pod killed and restarted).

The rule is the one /infrastructure keeps: **nothing is invented**. A query that fails, returns nothing, or
returns only non-numbers is named in `unavailable` and left out. It is never a zero or a plausible value, and
one broken query does not blank the others. Prometheus being down is a normal 200 with every series
unavailable.

The stored queries came from Core itself. The two derived ones are built from names that came from the
incident (namespace, deployment, pods), so each name is checked to be a plain Kubernetes name first; anything
else leaves that series unavailable and never reaches a query.
"""

from __future__ import annotations

import datetime
import functools
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from incidentgpt.api.v1 import schemas
from incidentgpt.api.v1.infrastructure import PrometheusLike, PromError, _matrix, _part, _utc

# Kept as module constants so the tests can state exactly what is asked.
Q_REPLICAS_UNAVAILABLE = 'kube_deployment_status_replicas_unavailable{{namespace="{ns}",deployment="{deployment}"}}'
Q_RESTARTS = 'sum(increase(kube_pod_container_status_restarts_total{{namespace="{ns}",pod=~"{pods}"}}[1m]))'

# The stored queries ran over a 10-minute lookback; the chart starts a little before that and ends a little
# after the evidence, for as long as the incident is live.
LOOKBACK = datetime.timedelta(minutes=10)
LEAD = datetime.timedelta(minutes=5)
TRAIL = datetime.timedelta(minutes=15)
DEFAULT_EVIDENCE_END = datetime.timedelta(minutes=2)
MAX_SPAN = datetime.timedelta(hours=3)
MAX_POINTS = 120
MIN_STEP_SECONDS = 15

_PLAIN_NAME = re.compile(r"^[a-z0-9]([-a-z0-9.]{0,251}[a-z0-9])?$")


@dataclass(frozen=True)
class Spec:
    name: str
    label: str
    unit: str
    scale: float


# In the order they are shown.
SPECS: tuple[Spec, ...] = (
    Spec("memory_ratio", "Memory, % of limit (highest pod)", "%", 100.0),
    Spec("cpu_usage_ratio", "CPU, % of limit (highest pod)", "%", 100.0),
    Spec("cpu_throttled_pct", "CPU throttled, % of periods (highest pod)", "%", 100.0),
    Spec("replicas_unavailable", "Replicas unavailable", "replicas", 1.0),
    Spec("container_restarts", "Container restarts per minute", "restarts", 1.0),
)
STORED = {"memory_ratio", "cpu_usage_ratio", "cpu_throttled_pct"}


def _plain(value: Any) -> str | None:
    return value if isinstance(value, str) and _PLAIN_NAME.match(value) else None


def _when(value: Any) -> datetime.datetime | None:
    if isinstance(value, datetime.datetime):
        moment = value
    elif isinstance(value, str):
        try:
            moment = datetime.datetime.fromisoformat(value)
        except ValueError:
            return None
    else:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=datetime.UTC)


def _window(incident: Mapping[str, Any], now: datetime.datetime) -> tuple[datetime.datetime, datetime.datetime]:
    pointers = incident.get("evidence_pointers") or {}
    window = pointers.get("window") if isinstance(pointers, Mapping) else None
    window = window if isinstance(window, Mapping) else {}
    detected = _when(incident.get("detected_at")) or now
    evidence_start = _when(window.get("start")) or detected - LOOKBACK
    evidence_end = _when(window.get("end")) or detected + DEFAULT_EVIDENCE_END
    start, end = evidence_start - LEAD, min(now, evidence_end + TRAIL)
    if end <= start:
        start = end - LOOKBACK - LEAD
    if end - start > MAX_SPAN:
        start = end - MAX_SPAN
    return start, end


def _step(start: datetime.datetime, end: datetime.datetime) -> int:
    """Whole seconds, rounded up to a multiple of five, so a window never returns more than ~MAX_POINTS points."""
    needed = math.ceil((end - start).total_seconds() / MAX_POINTS)
    return max(MIN_STEP_SECONDS, math.ceil(needed / 5) * 5)


def _queries(incident: Mapping[str, Any]) -> dict[str, str | None]:
    """The query for each series, or None where it cannot be built honestly."""
    pointers = incident.get("evidence_pointers")
    pointers = pointers if isinstance(pointers, Mapping) else {}
    stored = pointers.get("prometheus_queries")
    stored = stored if isinstance(stored, Mapping) else {}
    raw_scope = incident.get("scope")
    scope: Mapping[str, Any] = raw_scope if isinstance(raw_scope, Mapping) else {}

    queries: dict[str, str | None] = {
        name: stored[name] if isinstance(stored.get(name), str) and stored[name] else None for name in STORED
    }
    namespace, deployment = _plain(scope.get("namespace")), _plain(scope.get("deployment"))
    queries["replicas_unavailable"] = (
        Q_REPLICAS_UNAVAILABLE.format(ns=namespace, deployment=deployment) if namespace and deployment else None
    )
    pods = pointers.get("pods")
    names = [_plain(pod) for pod in pods] if isinstance(pods, list) and pods else []
    queries["container_restarts"] = (
        Q_RESTARTS.format(ns=namespace, pods="|".join(sorted({name for name in names if name})))
        if namespace and names and all(names)
        else None
    )
    return queries


def _read(
    prom: PrometheusLike, query: str, start: datetime.datetime, end: datetime.datetime, step: int, scale: float
) -> list[schemas.MetricPoint]:
    """One series: at each time, the highest value across the pods that answered. A point that is not a finite
    number was already dropped by the parser, so nothing is zeroed; no points at all is "no data"."""
    by_time: dict[float, float] = {}
    for _labels, points in _matrix(prom.query_range(query, start, end, f"{step}s")):
        for timestamp, value in points:
            by_time[timestamp] = max(by_time.get(timestamp, value), value)
    if not by_time:
        raise PromError("no data")
    return [
        schemas.MetricPoint(t=_utc(timestamp), value=round(max(0.0, by_time[timestamp] * scale), 1))
        for timestamp in sorted(by_time)
    ]


def build_incident_metrics(
    prom: PrometheusLike, incident: Mapping[str, Any], *, now: datetime.datetime
) -> schemas.IncidentMetrics:
    start, end = _window(incident, now)
    step = _step(start, end)
    queries = _queries(incident)
    unavailable: list[str] = []
    series: list[schemas.MetricSeries] = []
    for spec in SPECS:
        query = queries.get(spec.name)
        if query is None:
            unavailable.append(spec.name)
            continue
        points = _part(spec.name, functools.partial(_read, prom, query, start, end, step, spec.scale), unavailable)
        if points is not None:
            series.append(
                schemas.MetricSeries(name=spec.name, label=spec.label, unit=spec.unit, points=points)  # type: ignore[arg-type]
            )
    return schemas.IncidentMetrics(
        as_of=now,
        window_start=start,
        window_end=end,
        step_seconds=step,
        series=series,
        unavailable=unavailable,
    )
