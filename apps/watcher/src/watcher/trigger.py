"""POSTs a normalized trigger payload to IncidentGPT Core's
`/internal/incidents/trigger` endpoint when a watched row matches a
trigger condition. Persistence (db.insert_row) and triggering are
separate concerns -- this module only handles the wake-up signal, not
storage, and its failure never blocks the Postgres write.
"""
from __future__ import annotations

import logging
import os
from typing import Any

import httpx

logger = logging.getLogger(__name__)

# Maps a raw K8s `reason` (as captured by mapping.py) to the
# failure_family vocabulary used elsewhere in the system (matching the
# Correlation Engine's categories and the memory-exhaustion
# PrometheusRule's `failure_family` label).
TRIGGER_REASON_TO_FAILURE_FAMILY = {
    "OOMKilled": "memory_exhaustion",
    "CrashLoopBackOff": "pod_crash_loop",
    "ImagePullBackOff": "failed_deployment",
    "ErrImagePull": "failed_deployment",
    "FailedScheduling": "scheduling_failure",
    "BackOff": "pod_crash_loop",
}

CORE_TRIGGER_URL = os.environ.get(
    "CORE_TRIGGER_URL",
    "http://incidentgpt-core.incidentgpt.svc.cluster.local:8000/internal/incidents/trigger",
)


def failure_family_for_reason(reason: str | None) -> str | None:
    if reason is None:
        return None
    return TRIGGER_REASON_TO_FAILURE_FAMILY.get(reason)


def _workload_for_row(row: dict[str, Any]) -> str:
    """For Event rows, `resource_name` is the Event object's own
    auto-generated name (e.g. `payment-xyz.18d37f6c30eaecd4`), not the
    Pod it's about -- using that as `workload` would fingerprint
    differently per-event and never dedup against a Pod- or
    Alertmanager-sourced trigger for the same pod. Use the Event's
    `involved_object` name instead."""
    if row["resource_kind"] == "Event":
        involved_name = row["observed_state"]["involved_object"].get("name")
        if involved_name:
            return involved_name
    return row["resource_name"]


def maybe_send_trigger(row: dict[str, Any]) -> None:
    failure_family = failure_family_for_reason(row.get("reason"))
    if failure_family is None:
        return

    raw = dict(row)
    raw["timestamp"] = row["timestamp"].isoformat()
    payload = {
        "source": "watcher",
        "namespace": row["namespace"],
        "workload": _workload_for_row(row),
        "failure_family": failure_family,
        "reason": row["reason"],
        "detected_at": raw["timestamp"],
        "raw": raw,
    }
    try:
        httpx.post(CORE_TRIGGER_URL, json=payload, timeout=5.0)
    except httpx.HTTPError:
        logger.exception("failed to POST trigger to Core")
