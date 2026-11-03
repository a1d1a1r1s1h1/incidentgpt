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
import math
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


def _prom_last_values(metrics: dict[str, Any], name: str) -> list[float]:
    """The most recent readable sample of each series: where each pod ended up, not where it went on the way.

    A ratio of two rates is NaN while the container has had no CPU periods (an idle pod), and Prometheus returns
    that sample as "NaN". It says nothing either way, so it is skipped and the one before it is used."""
    result = (metrics.get(name) or {}).get("data", {}).get("result", [])
    latest: list[float] = []
    for series in result:
        for _timestamp, raw in reversed(series.get("values", [])):
            try:
                value = float(raw)
            except (TypeError, ValueError):
                continue
            if math.isfinite(value):
                latest.append(value)
                break
    return latest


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


def extract_cpu_throttled_pct(metrics: dict[str, Any], *, end_of_window: bool = False) -> dict[str, Any]:
    """The highest throttled share in the window (what a diagnosis is scored on), or, with `end_of_window`, the
    highest of each pod's latest reading (what verification asks: is anything still throttled at the end?).

    The peak cannot answer the second question. A fix that adds a replica brings a pod whose first minute is a
    startup burst of CPU; its one throttled sample would read as "not recovered" for good, whatever the
    workload did afterwards. Only the end of the window says whether the throttling stopped."""
    values = _prom_last_values(metrics, "cpu_throttled_pct") if end_of_window else _prom_values(metrics, "cpu_throttled_pct")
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


# Log excerpts (ADR-012): the one place raw log text reaches the AI. Bounded and cleaned on purpose; see
# `extract_log_excerpts`. The numbers are part of what an evaluation freezes with the prompt version.
MAX_LOG_LINES_PER_POD = 40
MAX_LOG_LINES = 120
LOG_LEAD_LINES = 10
MAX_LOG_CHARS = 300

_SECRET_WORDS = r"(?:password|passwd|secret|token|api[_-]?key|authorization|bearer)"
# `password=hunter2`, `Authorization: Bearer abc`: whatever follows an assignment is a value.
_SECRET_ASSIGNED = re.compile(rf"(?i)\b({_SECRET_WORDS})\b\s*[=:]\s*(?:bearer\s+)?\S+")
# `token abcdef123456`: after a bare space, only something that looks like a secret (long, with a digit), so
# "token expired" keeps its meaning.
_SECRET_SPACED = re.compile(rf"(?i)\b({_SECRET_WORDS})\b\s+(?=\S*\d)\S{{8,}}")


def _clean_log_line(line: str) -> str:
    # Imported here: the memory package already depends on the context package.
    from incidentgpt.memory.cases import sanitize_text

    redacted = _SECRET_ASSIGNED.sub(r"\1=[redacted]", line)
    redacted = _SECRET_SPACED.sub(r"\1=[redacted]", redacted)
    # A code fence inside a line must not be able to close the fence the prompt puts the excerpts in.
    return sanitize_text(redacted.replace("`", "'"), limit=MAX_LOG_CHARS)


def _log_entries(logs: dict[str, Any]) -> dict[str, list[tuple[int, str]]]:
    """`pod -> [(timestamp_ns, line)]`, oldest first. Malformed entries are skipped, never raised on."""
    by_pod: dict[str, list[tuple[int, str]]] = {}
    for name, result in sorted((logs or {}).items()):
        for stream in ((result or {}).get("data") or {}).get("result") or []:
            pod = ((stream or {}).get("stream") or {}).get("pod") or name
            for entry in (stream or {}).get("values") or []:
                if len(entry) < 2 or not isinstance(entry[1], str):
                    continue
                try:
                    timestamp_ns = int(entry[0])
                except (TypeError, ValueError):
                    continue
                by_pod.setdefault(pod, []).append((timestamp_ns, entry[1]))
    for entries in by_pod.values():
        entries.sort(key=lambda item: item[0])
    return by_pod


def extract_log_excerpts(logs: dict[str, Any], split_at: datetime.datetime) -> dict[str, Any]:
    """A bounded, cleaned slice of the scoped pods' own log lines, for the AI to read as evidence.

    Per pod: every error-looking line, plus the last `LOG_LEAD_LINES` before the trigger (what the pod was doing
    just before it failed). At most `MAX_LOG_LINES_PER_POD` lines per pod and `MAX_LOG_LINES` in all; over the
    limit, the latest errors are kept (the lead lines always are) and `truncated` says so. Every line is cleaned
    (secrets redacted, control and invisible characters and the code fence removed, length cut) and gets a stable
    id, `log:<pod>:<timestamp_ns>`, so the grounding check treats a log line like any other citable evidence.
    """
    split_ns = split_at.timestamp() * 1e9
    lines: list[dict[str, Any]] = []
    truncated = False
    seen_ids: set[str] = set()

    for pod, entries in sorted(_log_entries(logs).items()):
        lead = [index for index, (timestamp_ns, _line) in enumerate(entries) if timestamp_ns < split_ns][-LOG_LEAD_LINES:]
        errors = [index for index, (_ts, line) in enumerate(entries) if _ERROR_LINE.search(line)]
        wanted = sorted(set(lead) | set(errors))
        if len(wanted) > MAX_LOG_LINES_PER_POD:
            truncated = True
            room = max(MAX_LOG_LINES_PER_POD - len(lead), 0)
            latest_errors = [index for index in errors if index not in set(lead)][-room:] if room else []
            wanted = sorted(set(lead) | set(latest_errors))[:MAX_LOG_LINES_PER_POD]
        for index in wanted:
            timestamp_ns, raw_line = entries[index]
            line_id = f"log:{pod}:{timestamp_ns}"
            suffix = 1
            while line_id in seen_ids:
                line_id = f"log:{pod}:{timestamp_ns}:{suffix}"
                suffix += 1
            seen_ids.add(line_id)
            lines.append(
                {
                    "id": line_id,
                    "ts": datetime.datetime.fromtimestamp(timestamp_ns / 1e9, tz=datetime.timezone.utc).isoformat(),
                    "pod": pod,
                    "text": _clean_log_line(raw_line),
                }
            )

    if len(lines) > MAX_LOG_LINES:
        truncated = True
        lines = lines[:MAX_LOG_LINES]
    detail = {
        "lines": lines,
        "truncated": truncated,
        "limits": {
            "per_pod": MAX_LOG_LINES_PER_POD,
            "total": MAX_LOG_LINES,
            "lead": LOG_LEAD_LINES,
            "chars": MAX_LOG_CHARS,
        },
    }
    return _feature(len(lines) or None, [line["id"] for line in lines], detail)


def _as_isoformat(value: Any) -> Any:
    return value.isoformat() if hasattr(value, "isoformat") else value


def _deployment_rows_by_workload(
    k8s_rows: list[dict[str, Any]], workload: str | None
) -> dict[str, list[dict[str, Any]]]:
    """Deployment rows grouped by name, newest last.

    Grouping is not a tidiness measure. Comparing the first and last
    Deployment rows in an ungrouped list compares whichever two
    workloads happen to sit at the ends of it, and reports the
    difference between them as a change. That produced a literal
    "images changed from checkout:local to payment:local" -- two
    different Deployments, neither of which had changed -- and handed
    failed_deployment a 0.65 on a memory-exhaustion incident, beating
    the correct diagnosis. A workload can only be compared with itself.
    """
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in k8s_rows:
        if row.get("resource_kind") != "Deployment":
            continue
        name = row.get("resource_name") or ""
        if workload is not None and name != workload:
            continue
        grouped.setdefault(name, []).append(row)
    for rows in grouped.values():
        rows.sort(key=lambda row: row["timestamp"])
    return grouped


def extract_recent_deploy_diff(
    k8s_rows: list[dict[str, Any]],
    split_at: datetime.datetime,
    workload: str | None = None,
) -> dict[str, Any]:
    """Whether the incident's own workload changed spec in the window.

    `workload` scopes this to the Deployment under investigation when
    the caller knows it. An unrelated service rolling out during an
    incident is not evidence about this incident, and attributing it
    here is how a rollout of one service became the explanation for
    another service's OOM kill.
    """
    candidates = [
        rows for rows in _deployment_rows_by_workload(k8s_rows, workload).values()
        if len(rows) >= 2
    ]
    if not candidates:
        return _feature(False, [])

    # The workload with the most recent activity, so a stale group
    # cannot outrank the one that actually moved.
    ordered = max(candidates, key=lambda rows: rows[-1]["timestamp"])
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
    k8s_rows: list[dict[str, Any]],
    downstream_pods: set[str],
    split_at: datetime.datetime | None = None,
) -> dict[str, Any]:
    """Whether a downstream pod failed *during* this incident.

    Scoped to the incident window and to Pod rows, both for reasons
    found the hard way. The lookback reaches ten minutes back, so
    without the time bound a dependency that broke during an earlier
    experiment and has long since recovered still reads as failing now
    -- this fired True on a latency incident where nothing had errored
    at all, purely on OOM rows left behind by a previous trial. And
    Kubernetes re-emits Event objects on update with a fresh
    timestamp, so a resolved Event resurfaces looking current; only
    Pod-status rows report what is true at the moment they are written.
    """
    refs = [
        f"k8s_resource_event:{row['id']}"
        for row in k8s_rows
        if is_failure_row(row)
        and row.get("resource_name") in downstream_pods
        and (split_at is None or row["timestamp"] >= split_at)
    ]
    return _feature(bool(refs), refs)


# --- span-shape features ---------------------------------------------
#
# These exist to separate failure classes that look identical in scalar
# metrics. Elevated p99 alone cannot tell CPU throttling from a slow
# network hop from a failing dependency -- all three raise it. The
# discriminator is the *shape* of the trace: where the time went, and
# where the errors originated.


def _service_by_span_id(
    trace: dict[str, Any],
) -> tuple[dict[str, str], dict[str, dict[str, Any]]]:
    services: dict[str, str] = {}
    spans: dict[str, dict[str, Any]] = {}
    for batch in trace.get("batches", []):
        service_name = None
        for attr in (batch.get("resource") or {}).get("attributes", []):
            if attr.get("key") == "service.name":
                service_name = (attr.get("value") or {}).get("stringValue")
        for scope_span in batch.get("scopeSpans", []):
            for span in scope_span.get("spans", []):
                span_id = span.get("spanId")
                if not span_id:
                    continue
                spans[span_id] = span
                if service_name:
                    services[span_id] = service_name
    return services, spans


def _span_bounds(span: dict[str, Any]) -> tuple[float, float] | None:
    try:
        return float(span["startTimeUnixNano"]), float(span["endTimeUnixNano"])
    except (KeyError, TypeError, ValueError):
        return None


def _is_error_span(span: dict[str, Any]) -> bool:
    code = (span.get("status") or {}).get("code")
    return code in (2, "STATUS_CODE_ERROR")


def _is_client_span(span: dict[str, Any]) -> bool:
    return span.get("kind") in (3, "SPAN_KIND_CLIENT")


def extract_downstream_latency_share(
    traces: list[dict[str, Any]], split_at: datetime.datetime
) -> dict[str, Any]:
    """Of the time a request spent at its entry point, how much was
    spent waiting on another service.

    A high share means the caller was blocked, not busy -- the shape of
    a network or dependency problem. A low share with the same elevated
    latency means the caller itself was slow, which is what CPU
    throttling looks like. Only incident-window roots are measured, so
    this stays None until an enrichment tick has traces to read.

    A child counts as a wait when it is an outbound client call *or*
    belongs to another service. Both halves are needed. In a real OTel
    trace the root's direct children are the caller's own client spans
    -- the callee's server span is a grandchild -- so testing service
    ownership alone returns 0.0 for every well-formed trace. And the
    client half alone would miss a callee that is instrumented but
    whose caller is not.
    """
    split_ns = split_at.timestamp() * 1e9
    shares: list[float] = []
    refs: list[str] = []

    for entry in traces:
        trace = entry.get("trace") or {}
        services, spans = _service_by_span_id(trace)
        used = False
        for span_id, span in spans.items():
            if span.get("parentSpanId"):
                continue
            bounds = _span_bounds(span)
            if bounds is None or bounds[0] < split_ns:
                continue
            root_duration = bounds[1] - bounds[0]
            if root_duration <= 0:
                continue
            root_service = services.get(span_id)
            waited = 0.0
            for child_id, child in spans.items():
                if child.get("parentSpanId") != span_id:
                    continue
                if not _is_client_span(child) and services.get(child_id) == root_service:
                    continue
                child_bounds = _span_bounds(child)
                if child_bounds is not None:
                    waited += child_bounds[1] - child_bounds[0]
            shares.append(min(waited / root_duration, 1.0))
            used = True
        if used and entry.get("traceID"):
            refs.append(f"tempo:{entry['traceID']}")

    if not shares:
        return _feature(None, [])
    return _feature(sum(shares) / len(shares), refs, {"traces_measured": len(shares)})


def extract_downstream_error_origin(
    traces: list[dict[str, Any]], split_at: datetime.datetime
) -> dict[str, Any]:
    """Share of erroring incident-window traces whose error originates
    below the entry point rather than at it.

    This is what "errors originate downstream" means concretely. A
    service failing on its own and a service failing because its
    dependency is down produce the same error rate at the edge; only
    the origin separates them. None when nothing errored -- an absence
    of errors is no signal for this feature, not evidence that every
    dependency is healthy.

    An error counts as originating downstream when it is either
    attributed to another service *or* raised on an outbound client
    span. The second half is not a nicety: when a dependency is truly
    down it emits no span at all, so looking only at which service
    owns the erroring span would score a total outage 0.0 -- reading
    the most severe case as the caller's own fault.
    """
    split_ns = split_at.timestamp() * 1e9
    erroring_traces = 0
    downstream_origin = 0
    refs: list[str] = []

    for entry in traces:
        trace = entry.get("trace") or {}
        services, spans = _service_by_span_id(trace)
        roots = [
            span_id
            for span_id, span in spans.items()
            if not span.get("parentSpanId")
            and (_span_bounds(span) or (0.0, 0.0))[0] >= split_ns
        ]
        if not roots:
            continue

        error_spans = {
            span_id: span for span_id, span in spans.items() if _is_error_span(span)
        }
        if not error_spans:
            continue

        root_services = {services.get(span_id) for span_id in roots}
        from_below = any(
            (services.get(span_id) is not None and services.get(span_id) not in root_services)
            or _is_client_span(span)
            for span_id, span in error_spans.items()
        )

        erroring_traces += 1
        if from_below:
            downstream_origin += 1
        if entry.get("traceID"):
            refs.append(f"tempo:{entry['traceID']}")

    if erroring_traces == 0:
        return _feature(None, [])
    return _feature(
        downstream_origin / erroring_traces,
        refs,
        {"erroring_traces": erroring_traces, "downstream_origin": downstream_origin},
    )


# --- rollout features ------------------------------------------------

# Deliberately excludes CrashLoopBackOff: a container that starts fine
# and is then OOMKilled also backs off, so counting it here would let
# every memory-exhaustion trial quietly accumulate failed_deployment
# evidence. These reasons can only arise while *starting* a container,
# which is what a bad rollout breaks.
START_FAILURE_REASONS = frozenset(
    {
        "ImagePullBackOff",
        "ErrImagePull",
        "InvalidImageName",
        "CreateContainerConfigError",
        "CreateContainerError",
    }
)


# Reasons that mean a container is actually in trouble.
#
# An allowlist, because "any reason at all" is not one. Kubernetes puts
# benign lifecycle states in the same field -- ContainerCreating,
# Unknown and Completed together account for more than half the reasons
# this cluster has ever recorded -- and counting those as symptoms is
# not a rounding error. A stray `Unknown` row timed 1.4 seconds before
# a deliberately broken rollout became "the first symptom", made the
# deploy-to-symptom lag negative, and silenced the causal signal that
# was supposed to detect that exact rollout.
#
# Fails closed on purpose: an unrecognised reason is not treated as a
# failure. Getting that backwards costs a correct diagnosis, whereas
# missing a novel reason costs one signal's contribution.
POD_FAILURE_REASONS = frozenset(
    {
        "OOMKilled",
        "Error",
        "CrashLoopBackOff",
        "ContainerCannotRun",
        "DeadlineExceeded",
        "Evicted",
    }
) | START_FAILURE_REASONS


def is_failure_row(row: dict[str, Any]) -> bool:
    return row.get("resource_kind") == "Pod" and row.get("reason") in POD_FAILURE_REASONS


def extract_container_start_failures(k8s_rows: list[dict[str, Any]]) -> dict[str, Any]:
    refs: list[str] = []
    reasons: list[str] = []
    for row in k8s_rows:
        matched = row["reason"] if row.get("reason") in START_FAILURE_REASONS else None
        if matched is None:
            for status in _container_statuses(row):
                if status.get("waiting_reason") in START_FAILURE_REASONS:
                    matched = status["waiting_reason"]
                    break
        if matched:
            refs.append(f"k8s_resource_event:{row['id']}")
            reasons.append(matched)
    detail = {"reasons": sorted(set(reasons))} if reasons else None
    return _feature(len(refs), refs, detail)


def extract_deploy_symptom_lag(
    k8s_rows: list[dict[str, Any]],
    split_at: datetime.datetime,
    workload: str | None = None,
) -> dict[str, Any]:
    """Seconds from the last deployment spec change to the first pod
    failure that followed it.

    Order matters more than proximity here: a symptom that *precedes*
    the change cannot have been caused by it, so a negative lag is
    returned rather than collapsed to a magnitude. None when either
    side is missing -- a deploy with no subsequent symptom is not a
    failed deploy.
    """
    grouped = _deployment_rows_by_workload(k8s_rows, workload)
    candidates = [rows for rows in grouped.values() if len(rows) >= 2]
    deploys = max(candidates, key=lambda rows: rows[-1]["timestamp"]) if candidates else []
    symptoms = sorted(
        (row for row in k8s_rows if is_failure_row(row)),
        key=lambda row: row["timestamp"],
    )
    if len(deploys) < 2 or not symptoms:
        return _feature(None, [])

    changed = None
    previous = deploys[0]
    for row in deploys[1:]:
        before = previous.get("observed_state") or {}
        after = row.get("observed_state") or {}
        if any(before.get(field) != after.get(field) for field in ("images", "replicas_spec")):
            changed = row
        previous = row
    if changed is None:
        return _feature(None, [])

    first_symptom = symptoms[0]
    lag = (first_symptom["timestamp"] - changed["timestamp"]).total_seconds()
    refs = [
        f"k8s_resource_event:{changed['id']}",
        f"k8s_resource_event:{first_symptom['id']}",
    ]
    return _feature(
        lag,
        refs,
        {
            "deploy_changed_at": _as_isoformat(changed["timestamp"]),
            "first_symptom_at": _as_isoformat(first_symptom["timestamp"]),
            "first_symptom_reason": first_symptom.get("reason"),
        },
    )


def build_evidence_summary(
    raw: RawEvidence,
    detected_at: datetime.datetime,
    window_start: datetime.datetime,
    window_end: datetime.datetime,
    downstream_pods: set[str] | None = None,
    workload: str | None = None,
    end_of_window: bool = False,
) -> dict[str, Any]:
    rows = raw.k8s_resource_events
    return {
        "oom_killed_count": extract_oom_killed_count(rows),
        "restart_delta": extract_restart_delta(rows),
        "memory_peak_ratio": extract_memory_peak_ratio(raw.metrics),
        "cpu_throttled_pct": extract_cpu_throttled_pct(raw.metrics, end_of_window=end_of_window),
        "cpu_usage_ratio": extract_cpu_usage_ratio(raw.metrics),
        "p99_latency_delta": extract_p99_latency_delta(raw.traces, detected_at),
        "error_rate_delta": extract_error_rate_delta(raw.logs, detected_at, window_start, window_end),
        "log_excerpts": extract_log_excerpts(raw.logs, detected_at),
        "recent_deploy_diff": extract_recent_deploy_diff(rows, detected_at, workload),
        "dependency_error_correlation": extract_dependency_error_correlation(
            rows, downstream_pods or set(), detected_at
        ),
        "downstream_latency_share": extract_downstream_latency_share(raw.traces, detected_at),
        "downstream_error_origin": extract_downstream_error_origin(raw.traces, detected_at),
        "container_start_failures": extract_container_start_failures(rows),
        "deploy_symptom_lag_seconds": extract_deploy_symptom_lag(rows, detected_at, workload),
    }
