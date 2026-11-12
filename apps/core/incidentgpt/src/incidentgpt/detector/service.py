"""Trigger normalization and the open/dedup decision. The two trigger
sources (Watcher, Alertmanager) have different native payload shapes;
normalizing both into NormalizedTrigger here keeps the fingerprinting
and repository logic source-agnostic.
"""
from __future__ import annotations

import datetime
from typing import Any

import psycopg

from incidentgpt.detector import fingerprint, repository
from incidentgpt.detector.schemas import NormalizedTrigger


def normalize_watcher_payload(payload: dict[str, Any]) -> NormalizedTrigger:
    return NormalizedTrigger(
        source="watcher",
        namespace=payload["namespace"],
        workload=payload["workload"],
        failure_family=payload["failure_family"],
        reason=payload.get("reason"),
        detected_at=payload["detected_at"],
        raw=payload,
    )


def normalize_alertmanager_payload(payload: dict[str, Any]) -> list[NormalizedTrigger]:
    """Alertmanager's webhook body always carries a top-level `alerts`
    list; only currently-firing alerts become triggers here (a
    `resolved` status feeds Verification in a later phase, not
    detection)."""
    triggers = []
    for alert in payload.get("alerts", []):
        if alert.get("status") != "firing":
            continue
        labels = alert.get("labels", {})
        triggers.append(
            NormalizedTrigger(
                source="alertmanager",
                namespace=labels.get("namespace", "unknown"),
                # `pod` for a pod-level alert; `job` for a
                # service-level one, whose expression aggregates the
                # pod label away. Scope resolution accepts either.
                workload=labels.get("pod")
                or labels.get("job")
                or labels.get("alertname")
                or "unknown",
                failure_family=labels.get("failure_family", "unknown"),
                reason=labels.get("alertname"),
                detected_at=alert.get("startsAt") or datetime.datetime.now(datetime.timezone.utc),
                raw=alert,
            )
        )
    return triggers


def handle_trigger(conn: psycopg.Connection, trigger: NormalizedTrigger) -> tuple[str, bool]:
    """Returns (incident_id, created) -- created=False means the trigger was
    recorded against an existing incident instead of opening a duplicate:
    an open one with the same fingerprint (same minute), or one for the same
    namespace, workload and failure whose fix has been executed and is
    waiting for verification (a remediation disturbs its own pod, and the
    resulting triggers belong to the incident being fixed)."""
    fp = fingerprint.compute_fingerprint(
        trigger.namespace, trigger.workload, trigger.failure_family, trigger.detected_at
    )
    existing = repository.find_open_incident_by_fingerprint(conn, fp)
    if existing is None:
        try:
            existing = repository.find_remediated_incident(
                conn, trigger.namespace, trigger.workload, trigger.failure_family
            )
        except psycopg.errors.LockNotAvailable:
            # A decision on this pod's incident is still running and the bounded wait ran out. Carry on as
            # Core always did (open the incident) rather than hang the Watcher's request or fail it.
            conn.rollback()
            existing = None
    if existing is not None:
        repository.append_event(
            conn, existing, "trigger_received", actor_type="system", payload=trigger.model_dump(mode="json")
        )
        conn.commit()
        return str(existing), False

    incident_id = repository.create_incident(conn, fp, trigger.detected_at)
    repository.append_event(
        conn, incident_id, "detected", actor_type="system", payload=trigger.model_dump(mode="json")
    )
    conn.commit()
    return str(incident_id), True
