"""Service-to-service authentication for /internal/*.

The callers are the Watcher, Alertmanager's webhook and the evaluation harness: none of them can sign in to a
browser, so the console's cookie gate lets /internal/* through (api/login.py). That left the routes open to
anything that could reach the port, and they open incidents (starting AI calls) and freeze evidence. They now
require a shared bearer token, `INCIDENTGPT_INTERNAL_TOKEN`, supplied from a Kubernetes Secret.

Fail-closed, like the console login and the /api/v1 service tokens: with no token configured, or one shorter
than MIN_TOKEN_LENGTH (too short to be a secret), the routes answer 503 rather than admit everyone. The token
is read from the Authorization header only, never from the URL, and compared in constant time.
"""
from __future__ import annotations

import hmac
import os
from typing import Annotated

from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

TOKEN_ENV = "INCIDENTGPT_INTERNAL_TOKEN"
MIN_TOKEN_LENGTH = 32

_bearer = HTTPBearer(
    auto_error=False,
    description="The shared token of Core's in-cluster callers (Watcher, Alertmanager, evaluation harness).",
)


def require_internal_token(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> None:
    """A FastAPI dependency admitting only a request that carries the internal token."""
    expected = os.environ.get(TOKEN_ENV, "")
    if len(expected) < MIN_TOKEN_LENGTH:
        raise HTTPException(status_code=503, detail="internal access is not configured")
    presented = (credentials.credentials if credentials else "").encode()
    if not hmac.compare_digest(presented, expected.encode()):
        raise HTTPException(
            status_code=401,
            detail="invalid or missing credentials",
            headers={"WWW-Authenticate": "Bearer"},
        )
