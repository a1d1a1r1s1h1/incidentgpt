"""IncidentGPT Core FastAPI app. Phase 4 scope: health check and the
internal trigger endpoint the Watcher and Alertmanager both POST to.
"""
from __future__ import annotations

import logging
import os
from typing import Any

from fastapi import FastAPI
from kubernetes import client as k8s_client
from kubernetes import config as k8s_config

from incidentgpt import db
from incidentgpt.detector import repository, scope, service
from incidentgpt.detector.schemas import NormalizedTrigger

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = FastAPI(title="IncidentGPT Core")

try:
    k8s_config.load_incluster_config()
except k8s_config.ConfigException:
    k8s_config.load_kube_config()

_v1 = k8s_client.CoreV1Api()
_apps_v1 = k8s_client.AppsV1Api()
_discovery_v1 = k8s_client.DiscoveryV1Api()
_TEMPO_BASE_URL = os.environ.get("TEMPO_BASE_URL", "http://tempo.monitoring.svc.cluster.local:3200")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/internal/incidents/trigger")
def trigger(payload: dict[str, Any]) -> dict[str, Any]:
    """Accepts either shape and normalizes internally, since
    Alertmanager's webhook body format isn't something we control --
    it always POSTs its own fixed shape (a top-level `alerts` list),
    while the Watcher POSTs its own already-normalized-ish shape."""
    if "alerts" in payload:
        triggers = service.normalize_alertmanager_payload(payload)
    else:
        triggers = [service.normalize_watcher_payload(payload)]

    results = []
    with db.get_connection() as conn:
        for t in triggers:
            incident_id, created = service.handle_trigger(conn, t)
            if created:
                _try_compute_scope(conn, incident_id, t)
            results.append({"incident_id": incident_id, "created": created})
    return {"results": results}


def _try_compute_scope(conn: Any, incident_id: str, trigger_payload: NormalizedTrigger) -> None:
    """Scope computation reads live cluster state and Tempo for a pod
    that may already be gone by the time we look (it's the whole
    premise of this system that pods get OOMKilled/replaced) -- that's
    an expected failure mode, not a bug, so it's caught and logged
    rather than failing the trigger request that already recorded the
    incident."""
    try:
        computed = scope.compute_scope(
            _v1,
            _apps_v1,
            _discovery_v1,
            _TEMPO_BASE_URL,
            trigger_payload.namespace,
            trigger_payload.workload,
            trigger_payload.detected_at,
        )
        repository.update_scope(conn, incident_id, computed)
        conn.commit()
    except Exception:
        logger.exception("scope computation failed for incident %s", incident_id)
