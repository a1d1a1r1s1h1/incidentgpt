"""IncidentGPT Core FastAPI app. Phase 4 scope: health check and the
internal trigger endpoint the Watcher and Alertmanager both POST to.
"""
from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI

from incidentgpt import db
from incidentgpt.detector import service

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = FastAPI(title="IncidentGPT Core")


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
            results.append({"incident_id": incident_id, "created": created})
    return {"results": results}
