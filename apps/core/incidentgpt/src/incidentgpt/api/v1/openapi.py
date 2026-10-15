"""The /api/v1 OpenAPI document, built without the real app.

The real app loads a kubeconfig at import time, so it cannot be imported
just to read its schema. A minimal FastAPI app that mounts only the v1
router produces the identical contract with no cluster, database or
credentials -- which is what lets a test and a script generate it
anywhere. `scripts/export_openapi.py` writes it to docs/api/openapi.json.
"""
from __future__ import annotations

from typing import Any

from fastapi import FastAPI

from incidentgpt.api.v1 import router as v1_router

TITLE = "IncidentGPT Core API"
VERSION = "1.0.0"
DESCRIPTION = (
    "Read-only JSON API over IncidentGPT's incidents, for the React frontend's server. "
    "Authenticated with a scoped service token (never a browser); no write operations."
)


def build_schema() -> dict[str, Any]:
    app = FastAPI(title=TITLE, version=VERSION, description=DESCRIPTION)
    app.include_router(v1_router.router)
    return app.openapi()
