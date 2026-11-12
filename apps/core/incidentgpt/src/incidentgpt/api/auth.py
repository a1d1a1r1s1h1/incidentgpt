"""Login logic for the operations console: one operator, signed sessions.

This is deliberately small and stdlib-only. The console can approve and
execute real remediation actions against the cluster, so it must not be
reachable by anyone who can merely reach the port -- but it is a single
shared operator account over a port-forward, not multi-user
authentication. The Sprint 5 security review is where credential scoping
and per-person audit trails belong.

Fail-closed: with any of the three settings missing, no login can
succeed and no session can verify. There is no default credential in
the code; the local cluster's manifest supplies a dev-only one, the same
way it supplies the Postgres dev password.

Everything reads its configuration from an explicit `env` mapping
(defaulting to the process environment) so tests never depend on, or
leak into, the real environment.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import os
import time
from collections.abc import Mapping
from contextvars import ContextVar, Token
from urllib.parse import urlsplit

USER_ENV = "INCIDENTGPT_OPERATOR_USER"
PASSWORD_ENV = "INCIDENTGPT_OPERATOR_PASSWORD"
SECRET_ENV = "INCIDENTGPT_SESSION_SECRET"

MIN_SECRET_LENGTH = 16
SESSION_TTL_SECONDS = 8 * 60 * 60
# A failed login waits this long before answering, so guessing is slow.
FAILURE_DELAY_SECONDS = 0.6


# Who is signed in for the request being handled. The login gate has already verified the session cookie; it binds
# the account here so the routes behind it (approve, reject) can record it in the audit trail without each one
# re-reading the cookie. A ContextVar is per request, and is copied into the worker thread a sync route runs in.
_current_operator: ContextVar[str | None] = ContextVar("incidentgpt_operator", default=None)


def current_operator() -> str | None:
    """The account whose valid session this request carries, or None (no session, or called outside a request)."""
    return _current_operator.get()


def bind_operator(username: str) -> Token[str | None]:
    return _current_operator.set(username)


def unbind_operator(token: Token[str | None]) -> None:
    _current_operator.reset(token)


def _env(env: Mapping[str, str] | None) -> Mapping[str, str]:
    return os.environ if env is None else env


def configured(env: Mapping[str, str] | None = None) -> bool:
    values = _env(env)
    return (
        bool(values.get(USER_ENV))
        and bool(values.get(PASSWORD_ENV))
        and len(values.get(SECRET_ENV, "")) >= MIN_SECRET_LENGTH
    )


def check_credentials(
    username: str | None, password: str | None, env: Mapping[str, str] | None = None
) -> bool:
    values = _env(env)
    if not configured(values):
        return False
    # Both comparisons always run, so the answer's timing does not reveal
    # which of the two was wrong.
    user_ok = hmac.compare_digest((username or "").encode(), values[USER_ENV].encode())
    password_ok = hmac.compare_digest((password or "").encode(), values[PASSWORD_ENV].encode())
    return user_ok and password_ok


def _sign(payload: str, secret: str) -> str:
    return hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()


def issue_session(
    username: str,
    *,
    now: float | None = None,
    ttl: int = SESSION_TTL_SECONDS,
    env: Mapping[str, str] | None = None,
) -> str:
    values = _env(env)
    if not configured(values):
        raise RuntimeError("console login is not configured")
    issued = time.time() if now is None else now
    raw = f"{username}|{int(issued) + ttl}"
    payload = base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")
    return f"{payload}.{_sign(payload, values[SECRET_ENV])}"


def verify_session(
    token: str | None,
    *,
    now: float | None = None,
    env: Mapping[str, str] | None = None,
) -> str | None:
    """The username a valid, unexpired session belongs to, else None."""
    values = _env(env)
    if not token or not configured(values):
        return None
    parts = token.split(".")
    if len(parts) != 2:
        return None
    payload, signature = parts
    expected = _sign(payload, values[SECRET_ENV])
    if not hmac.compare_digest(signature.encode(), expected.encode()):
        return None
    try:
        raw = base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)).decode()
        username, expiry = raw.rsplit("|", 1)
        expires = int(expiry)
    except (ValueError, UnicodeDecodeError, binascii.Error):
        return None
    current = time.time() if now is None else now
    if current >= expires:
        return None
    return username


def safe_next(value: str | None) -> str:
    """Where a successful login may send the browser: this site only.

    Anything that could leave the site (another host, a scheme, a
    protocol-relative `//`, a backslash trick, header injection) goes
    home instead, so the login form cannot be used as an open redirect.
    """
    if not value or not isinstance(value, str):
        return "/"
    if not value.startswith("/") or value.startswith("//") or "\\" in value:
        return "/"
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        return "/"
    parts = urlsplit(value)
    if parts.scheme or parts.netloc:
        return "/"
    if parts.path in ("/login", "/logout"):
        return "/"
    return value
