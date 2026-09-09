"""Evidence extraction: raw telemetry in, structured features out.

Every feature carries `evidence_refs` pointing at the specific source
records it was derived from, so a downstream diagnosis can always be
traced back to where a number came from rather than being an unsourced
assertion.

Pure functions over plain data -- no I/O, no clients -- so the whole
extraction layer is unit-testable against fixture payloads.
"""
from __future__ import annotations

import datetime
import re
from typing import Any

from incidentgpt.context.schemas import RawEvidence

_ERROR_LINE = re.compile(r"\b(error|exception|traceback|fatal)\b|\s5\d\d\s", re.IGNORECASE)


def _feature(value: Any, refs: list[str], detail: dict[str, Any] | None = None) -> dict[str, Any]:
    feature: dict[str, Any] = {"value": value, "evidence_refs": refs}
    if detail:
        feature["detail"] = detail
    return feature


def _percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = pct / 100.0 * (len(ordered) - 1)
    low = int(rank)
    high = min(low + 1, len(ordered) - 1)
    weight = rank - low
    return ordered[low] * (1 - weight) + ordered[high] * weight


def _prom_values(metrics: dict[str, Any], name: str) -> list[float]:
    result = (metrics.get(name) or {}).get("data", {}).get("result", [])
    values: list[float] = []
    for series in result:
        for _timestamp, raw in series.get("values", []):
            try:
                values.append(float(raw))
            except (TypeError, ValueError):
                continue
    return values


def _container_statuses(row: dict[str, Any]) -> list[dict[str, Any]]:
    return (row.get("observed_state") or {}).get("container_statuses") or []


def extract_oom_killed_count(k8s_rows: list[dict[str, Any]]) -> dict[str, Any]:
    refs = [f"k8s_resource_event:{row['id']}" for row in k8s_rows if row.get("reason") == "OOMKilled"]
    return _feature(len(refs), refs)


def extract_restart_delta(k8s_rows: list[dict[str, Any]]) -> dict[str, Any]:
    observed: list[tuple[int, str]] = []
    for row in k8s_rows:
        if row.get("resource_kind") != "Pod":
            continue
        for status in _container_statuses(row):
            count = status.get("restart_count")
            if isinstance(count, int):
                observed.append((count, f"k8s_resource_event:{row['id']}"))
    if not observed:
        return _feature(None, [])
    lowest = min(observed, key=lambda item: item[0])
    highest = max(observed, key=lambda item: item[0])
    refs = list(dict.fromkeys([lowest[1], highest[1]]))
    return _feature(highest[0] - lowest[0], refs, {"min": lowest[0], "max": highest[0]})


def extract_memory_peak_ratio(metrics: dict[str, Any]) -> dict[str, Any]:
    values = _prom_values(metrics, "memory_ratio")
    return _feature(max(values) if values else None, ["prometheus:memory_ratio"] if values else [])


def extract_cpu_throttled_pct(metrics: dict[str, Any]) -> dict[str, Any]:
    values = _prom_values(metrics, "cpu_throttled_pct")
    return _feature(max(values) if values else None, ["prometheus:cpu_throttled_pct"] if values else [])


def extract_cpu_usage_ratio(metrics: dict[str, Any]) -> dict[str, Any]:
    values = _prom_values(metrics, "cpu_usage_ratio")
    return _feature(max(values) if values else None, ["prometheus:cpu_usage_ratio"] if values else [])


def _root_span_durations(
    traces: list[dict[str, Any]], split_at: datetime.datetime
) -> tuple[list[float], list[float], list[str]]:
    """Returns (baseline_ms, incident_ms, refs), splitting root spans by
    whether they started before or after split_at."""
    split_ns = split_at.timestamp() * 1e9
    baseline: list[float] = []
    incident: list[float] = []
    refs: list[str] = []
    for entry in traces:
        trace_id = entry.get("traceID")
        used = False
        for batch in (entry.get("trace") or {}).get("batches", []):
            for scope_span in batch.get("scopeSpans", []):
                for span in scope_span.get("spans", []):
                    if span.get("parentSpanId"):
                        continue
                    try:
                        start = float(span["startTimeUnixNano"])
                        end = float(span["endTimeUnixNano"])
                    except (KeyError, TypeError, ValueError):
                        continue
                    duration_ms = (end - start) / 1e6
                    (incident if start >= split_ns else baseline).append(duration_ms)
                    used = True
        if used and trace_id:
            refs.append(f"tempo:{trace_id}")
    return baseline, incident, refs


def extract_p99_latency_delta(
    traces: list[dict[str, Any]], split_at: datetime.datetime
) -> dict[str, Any]:
    baseline, incident, refs = _root_span_durations(traces, split_at)
    p99_baseline = _percentile(baseline, 99)
    p99_incident = _percentile(incident, 99)
    detail = {"p99_baseline_ms": p99_baseline, "p99_incident_ms": p99_incident}
    if p99_baseline is None or p99_incident is None or p99_baseline == 0:
        return _feature(None, refs, detail)
    return _feature((p99_incident - p99_baseline) / p99_baseline, refs, detail)


def extract_error_rate_delta(
    logs: dict[str, Any],
    split_at: datetime.datetime,
    window_start: datetime.datetime,
    window_end: datetime.datetime,
) -> dict[str, Any]:
    split_ns = split_at.timestamp() * 1e9
    baseline_errors = 0
    incident_errors = 0
    refs: list[str] = []

    for name, result in logs.items():
        matched = False
        for stream in (result or {}).get("data", {}).get("result", []):
            for entry in stream.get("values", []):
                if len(entry) < 2:
                    continue
                try:
                    timestamp_ns = float(entry[0])
                except (TypeError, ValueError):
                    continue
                if not _ERROR_LINE.search(entry[1] or ""):
                    continue
                matched = True
                if timestamp_ns >= split_ns:
                    incident_errors += 1
                else:
                    baseline_errors += 1
        if matched:
            refs.append(f"loki:{name}")

    baseline_seconds = max((split_at - window_start).total_seconds(), 1.0)
    incident_seconds = max((window_end - split_at).total_seconds(), 1.0)
    baseline_rate = baseline_errors / baseline_seconds
    incident_rate = incident_errors / incident_seconds
    detail = {
        "baseline_errors": baseline_errors,
        "incident_errors": incident_errors,
        "baseline_rate_per_s": baseline_rate,
        "incident_rate_per_s": incident_rate,
    }
    if baseline_rate == 0:
        # Nothing to divide by: report the absolute incident rate rather
        # than an infinite ratio, and None when there's no signal at all.
        return _feature(None if incident_rate == 0 else incident_rate, refs, detail)
    return _feature((incident_rate - baseline_rate) / baseline_rate, refs, detail)


def _as_isoformat(value: Any) -> Any:
    return value.isoformat() if hasattr(value, "isoformat") else value


def extract_recent_deploy_diff(
    k8s_rows: list[dict[str, Any]], split_at: datetime.datetime
) -> dict[str, Any]:
    deployment_rows = [row for row in k8s_rows if row.get("resource_kind") == "Deployment"]
    if len(deployment_rows) < 2:
        return _feature(False, [])

    ordered = sorted(deployment_rows, key=lambda row: row["timestamp"])
    first, last = ordered[0], ordered[-1]
    before = first.get("observed_state") or {}
    after = last.get("observed_state") or {}

    changed = {
        field: {"from": before.get(field), "to": after.get(field)}
        for field in ("images", "replicas_spec")
        if before.get(field) != after.get(field)
    }
    if not changed:
        return _feature(False, [])

    refs = [f"k8s_resource_event:{first['id']}", f"k8s_resource_event:{last['id']}"]
    detail = {
        "changed": changed,
        "changed_at": _as_isoformat(last["timestamp"]),
        "within_incident_window": last["timestamp"] >= split_at,
    }
    return _feature(True, refs, detail)


def extract_dependency_error_correlation(
    k8s_rows: list[dict[str, Any]], downstream_pods: set[str]
) -> dict[str, Any]:
    refs = [
        f"k8s_resource_event:{row['id']}"
        for row in k8s_rows
        if row.get("reason") and row.get("resource_name") in downstream_pods
    ]
    return _feature(bool(refs), refs)


def build_evidence_summary(
    raw: RawEvidence,
    detected_at: datetime.datetime,
    window_start: datetime.datetime,
    window_end: datetime.datetime,
    downstream_pods: set[str] | None = None,
) -> dict[str, Any]:
    rows = raw.k8s_resource_events
    return {
        "oom_killed_count": extract_oom_killed_count(rows),
        "restart_delta": extract_restart_delta(rows),
        "memory_peak_ratio": extract_memory_peak_ratio(raw.metrics),
        "cpu_throttled_pct": extract_cpu_throttled_pct(raw.metrics),
        "cpu_usage_ratio": extract_cpu_usage_ratio(raw.metrics),
        "p99_latency_delta": extract_p99_latency_delta(raw.traces, detected_at),
        "error_rate_delta": extract_error_rate_delta(raw.logs, detected_at, window_start, window_end),
        "recent_deploy_diff": extract_recent_deploy_diff(rows, detected_at),
        "dependency_error_correlation": extract_dependency_error_correlation(
            rows, downstream_pods or set()
        ),
    }
