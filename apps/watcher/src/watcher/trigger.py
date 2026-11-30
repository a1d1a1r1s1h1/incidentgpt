"""POSTs a normalized trigger payload to IncidentGPT Core's
`/internal/incidents/trigger` endpoint when a watched row matches a
trigger condition. Persistence (db.insert_row) and triggering are
separate concerns -- this module only handles the wake-up signal, not
storage, and its failure never blocks the Postgres write.
"""
from __future__ import annotations

import datetime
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


# Reasons a pod row takes from a container's `lastState.terminated`: a record of something that HAPPENED, not
# a state the pod is in. Kubernetes leaves it on the pod for the pod's whole life, so every later update of the
# pod (a restart, a readiness change, the updates while a remediation deletes it) still carries it.
TERMINATION_REASONS = frozenset({"OOMKilled"})

# How long after it finished a termination still counts as news. An OOM kill reaches the Watcher within seconds;
# anything older is the same old kill being read again, and must not open an incident of its own.
STALE_TERMINATION_SECONDS = int(os.environ.get("WATCHER_STALE_TERMINATION_SECONDS", "120"))


def failure_family_for_reason(reason: str | None) -> str | None:
    if reason is None:
        return None
    return TRIGGER_REASON_TO_FAILURE_FAMILY.get(reason)


INTERNAL_TOKEN_ENV = "INCIDENTGPT_INTERNAL_TOKEN"


def _auth_headers() -> dict[str, str]:
    """Core's /internal/* routes require the shared bearer token (from a Kubernetes Secret). Without one every
    trigger would be refused, which looks like "nothing is wrong" from outside, so say so loudly."""
    token = os.environ.get(INTERNAL_TOKEN_ENV)
    if not token:
        logger.warning("%s is not set: Core will refuse this trigger", INTERNAL_TOKEN_ENV)
        return {}
    return {"Authorization": f"Bearer {token}"}


def _termination_is_stale(row: dict[str, Any]) -> bool:
    """True when the row's reason is a past termination that finished long before this update.

    If the finish time is missing the age cannot be told, and the answer is False: keep reporting, as before,
    rather than risk hiding a real failure."""
    reason = row.get("reason")
    if row.get("resource_kind") != "Pod" or reason not in TERMINATION_REASONS:
        return False
    ages = []
    for status in (row.get("observed_state") or {}).get("container_statuses") or []:
        if status.get("last_terminated_reason") != reason:
            continue
        finished = status.get("last_terminated_finished_at")
        if finished is None:
            return False
        ages.append(row["timestamp"] - datetime.datetime.fromisoformat(finished))
    # The newest termination decides: one fresh kill among old ones is still news.
    return bool(ages) and min(ages) > datetime.timedelta(seconds=STALE_TERMINATION_SECONDS)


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
    if _termination_is_stale(row):
        logger.debug("ignoring an old %s on %s: it finished long before this update", row["reason"], row["resource_name"])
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
        response = httpx.post(CORE_TRIGGER_URL, json=payload, headers=_auth_headers(), timeout=5.0)
    except httpx.HTTPError:
        logger.exception("failed to POST trigger to Core")
        return
    status = getattr(response, "status_code", None)
    if status in (401, 503):
        logger.error("Core refused the trigger (HTTP %s): check %s", status, INTERNAL_TOKEN_ENV)
