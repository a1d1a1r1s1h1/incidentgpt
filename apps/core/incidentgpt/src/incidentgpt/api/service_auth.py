"""Service-to-service authentication for the JSON API (/api/v1).

The caller is the frontend's server (a backend-for-frontend), not a
browser: there is no CORS and no cookie. It presents a scoped bearer
token from `INCIDENTGPT_API_TOKENS`, a comma-separated list of
`scope:token` pairs. Scopes are `read` (every GET) and `approve`
(reserved for the remediation endpoints, which do not exist yet); an
`approve` token also satisfies `read`. Two tokens for the same scope are
allowed, so a token can be rotated without downtime.

Fail-closed, like the console login: with no valid token configured every
request is refused (503, "not configured") rather than allowed. A
malformed entry -- unknown scope, token under 32 characters, or one token
listed under two scopes -- is ignored and warned about, never guessed at,
and does not disable the valid entries beside it.

The caller may also say which human it acts for (`X-IncidentGPT-Actor`).
That is a CLAIM, carried for audit only: `actor_verified` is always False
here and nothing may authorize on it. Before any remediation endpoint
exists it needs real verification of the human's own signed token, so the
backend decides for itself who may approve rather than trusting the
frontend's word.
"""
from __future__ import annotations

import hmac
import logging
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Annotated

from fastapi import Depends, Header, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

logger = logging.getLogger(__name__)

TOKENS_ENV = "INCIDENTGPT_API_TOKENS"
ACTOR_HEADER = "X-IncidentGPT-Actor"
MIN_TOKEN_LENGTH = 32
MAX_ACTOR_LENGTH = 200
SCOPES = ("read", "approve")

# Required scope -> the token scopes that satisfy it.
_SATISFIED_BY: dict[str, frozenset[str]] = {
    "read": frozenset({"read", "approve"}),
    "approve": frozenset({"approve"}),
}

_bearer = HTTPBearer(
    auto_error=False,
    description="A scoped service token held by the frontend's server (never a browser).",
)


@dataclass(frozen=True)
class Principal:
    """Who is calling. `actor_claim` is unverified -- audit use only."""

    scope: str
    actor_claim: str | None = None
    actor_verified: bool = field(default=False, init=False)


def load_tokens(env: Mapping[str, str] | None = None) -> dict[str, str]:
    """token -> scope, from the environment. Malformed entries are dropped."""
    raw = (os.environ if env is None else env).get(TOKENS_ENV, "")
    found: dict[str, str] = {}
    ambiguous: set[str] = set()
    for entry in raw.split(","):
        entry = entry.strip()
        if not entry:
            continue
        scope, separator, token = entry.partition(":")
        scope, token = scope.strip(), token.strip()
        if not separator or scope not in SCOPES or len(token) < MIN_TOKEN_LENGTH:
            # Never log the token itself, only that an entry was unusable.
            logger.warning("ignoring an unusable %s entry (scope=%r)", TOKENS_ENV, scope[:20])
            continue
        if token in found and found[token] != scope:
            ambiguous.add(token)
        found[token] = scope
    for token in ambiguous:
        logger.warning("ignoring a token listed under two scopes in %s", TOKENS_ENV)
        del found[token]
    return found


def _clean_actor(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned or any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        return None
    return cleaned[:MAX_ACTOR_LENGTH]


def require_scope(scope: str) -> Callable[..., Principal]:
    """A FastAPI dependency admitting only tokens that satisfy `scope`."""
    if scope not in _SATISFIED_BY:
        raise ValueError(f"unknown scope {scope!r}")
    allowed = _SATISFIED_BY[scope]

    def dependency(
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
        actor: Annotated[str | None, Header(alias=ACTOR_HEADER)] = None,
    ) -> Principal:
        tokens = load_tokens()
        if not tokens:
            raise HTTPException(status_code=503, detail="API access is not configured")
        presented = (credentials.credentials if credentials else "").encode()
        granted: str | None = None
        # Compared against every configured token, with no early exit, so
        # the time taken does not reveal how much of a token matched.
        for token, token_scope in tokens.items():
            if hmac.compare_digest(presented, token.encode()):
                granted = token_scope
        if granted is None:
            raise HTTPException(
                status_code=401,
                detail="invalid or missing credentials",
                headers={"WWW-Authenticate": "Bearer"},
            )
        if granted not in allowed:
            raise HTTPException(status_code=403, detail="token does not allow this operation")
        return Principal(scope=granted, actor_claim=_clean_actor(actor))

    return dependency
