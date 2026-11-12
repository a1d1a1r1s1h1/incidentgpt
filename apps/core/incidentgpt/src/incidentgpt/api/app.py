"""IncidentGPT Core FastAPI app. Detection (trigger endpoint, dedup,
scope) plus the Context Builder's initial build, its incremental
enrichment worker, and on-demand Evidence Snapshots.
"""
from __future__ import annotations

import datetime
import logging
import os
import threading
from typing import Any

from fastapi import Depends, FastAPI, HTTPException
from kubernetes import client as k8s_client
from kubernetes import config as k8s_config

from incidentgpt import db
from incidentgpt.context import builder as context_builder
from incidentgpt.context import enrichment, snapshot
from incidentgpt.context import repository as context_repository
from incidentgpt.context.clients import LokiClient, PrometheusClient, TempoClient
from incidentgpt.detector import repository, scope, service
from incidentgpt.detector.schemas import NormalizedTrigger
from incidentgpt.api import internal_auth, login, ui
from incidentgpt.api.v1 import router as v1_router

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
_PROMETHEUS_URL = os.environ.get(
    "PROMETHEUS_URL", "http://kps-kube-prometheus-stack-prometheus.monitoring.svc.cluster.local:9090"
)
_LOKI_URL = os.environ.get("LOKI_URL", "http://loki.monitoring.svc.cluster.local:3100")
_SNAPSHOT_DIR = os.environ.get("SNAPSHOT_DIR", "/data/snapshots")


def _basic_auth_from_env(prefix: str) -> tuple[str, str] | None:
    """None (no credentials sent) for the in-cluster stores this
    project runs against locally. A hosted store -- Grafana Cloud, for
    the optional cloud-hosted path in infra/azure -- requires HTTP
    Basic Auth on every request; set `{prefix}_BASIC_AUTH_USER` and
    `{prefix}_BASIC_AUTH_PASSWORD` to turn it on without touching any
    call site. (Same helper as api/ui.py's -- duplicated rather than
    shared to avoid a circular import, since ui.py already imports
    from this module's sibling package, not the reverse.)"""
    user = os.environ.get(f"{prefix}_BASIC_AUTH_USER")
    password = os.environ.get(f"{prefix}_BASIC_AUTH_PASSWORD")
    if user and password:
        return (user, password)
    return None


_context_clients = context_builder.ContextClients(
    prometheus=PrometheusClient(_PROMETHEUS_URL, auth=_basic_auth_from_env("PROMETHEUS")),
    loki=LokiClient(_LOKI_URL, auth=_basic_auth_from_env("LOKI")),
    tempo=TempoClient(_TEMPO_BASE_URL, auth=_basic_auth_from_env("TEMPO")),
    k8s_core=_v1,
)


@app.on_event("startup")
def _start_enrichment_worker() -> None:
    thread = threading.Thread(
        target=enrichment.worker_loop,
        args=(_context_clients, db.get_connection),
        daemon=True,
        name="enrichment-worker",
    )
    thread.start()


app.include_router(ui.router)
# The read-only JSON API for the React frontend's server. Authenticated by
# its own scoped service token (api/service_auth.py), not the cookie login.
app.include_router(v1_router.router)
# The login gate: browser pages and the approve/reject forms need a session;
# /health and /internal/* (Watcher, alert webhook, evaluation harness) do not: /internal/* has its own shared
# bearer token instead (api/internal_auth.py).
login.install(app)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/internal/incidents/trigger", dependencies=[Depends(internal_auth.require_internal_token)])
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
                computed_scope = _try_compute_scope(conn, incident_id, t)
                _try_initial_context_build(conn, incident_id, t, computed_scope)
            results.append({"incident_id": incident_id, "created": created})
    return {"results": results}


@app.post(
    "/internal/incidents/{incident_id}/snapshot", dependencies=[Depends(internal_auth.require_internal_token)]
)
def create_snapshot(incident_id: str) -> dict[str, Any]:
    """Freezes the incident's evidence over the full analysis window.

    Rebuilt at freeze time over T-10m -> T+2m rather than reusing the
    latest live build, because that full window is what the Evaluation
    Harness scores against -- the live builds are deliberately cut
    short so diagnosis can start early."""
    with db.get_connection() as conn:
        incident = context_repository.load_incident(conn, incident_id)
        if incident is None:
            raise HTTPException(status_code=404, detail="incident not found")

        window_end = incident["detected_at"] + datetime.timedelta(minutes=2)
        raw, summary, _pointers = context_builder.build_context(
            _context_clients, conn, incident["scope"] or {}, incident["detected_at"], now=window_end
        )
        snapshot_id, digest, directory = snapshot.freeze(
            raw, summary, incident_id, _SNAPSHOT_DIR
        )
        context_repository.record_snapshot(conn, incident_id, snapshot_id, digest)
        repository.append_event(
            conn,
            incident_id,
            "evidence_snapshot_frozen",
            actor_type="system",
            payload={"evidence_snapshot_id": snapshot_id, "snapshot_hash": digest},
        )
        conn.commit()

    return {
        "incident_id": incident_id,
        "evidence_snapshot_id": snapshot_id,
        "snapshot_hash": digest,
        "path": str(directory),
    }


def _try_initial_context_build(
    conn: Any, incident_id: str, trigger_payload: NormalizedTrigger, computed_scope: dict[str, Any] | None
) -> None:
    """The initial build counts as enrichment tick 1; the worker picks
    up the remaining ticks from `next_enrichment_at`."""
    try:
        enrichment.run_enrichment_tick(
            _context_clients,
            conn,
            incident_id,
            trigger_payload.detected_at,
            computed_scope,
            completed_ticks=0,
        )
    except Exception:
        logger.exception("initial context build failed for incident %s", incident_id)
        conn.rollback()


def _try_compute_scope(
    conn: Any, incident_id: str, trigger_payload: NormalizedTrigger
) -> dict[str, Any] | None:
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
        return computed
    except Exception:
        logger.exception("scope computation failed for incident %s", incident_id)
        return None
