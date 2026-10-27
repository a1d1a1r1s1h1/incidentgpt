"""The gateway's ASGI app: authenticate, allowlist, validate, forward, sanitise.

What it is for: a public tunnel (Cloudflare) points at THIS app, never at the IncidentGPT
API. The hosted frontend's server calls the gateway; the gateway calls the API on
localhost with the API's own read token, which therefore never leaves this machine.

Order of checks for every request, each one fail-closed:

1. rate limit and lockout (per client), so guessing a token is slow;
2. bearer token, compared in constant time. Without a valid one EVERY path is a plain
   401, so an unauthenticated caller cannot tell which routes exist;
3. the path must be one of the approved routes (ROUTES below), exactly (no `/internal/*`, no console,
   no docs, no `/api/v1/<anything else>`, no encoded or odd paths);
4. the method must be GET (writes are 405 on approved routes, 404 elsewhere);
5. the query string must be exactly the parameters that route takes, with bounded
   values. The query forwarded upstream is REBUILT from those values, never copied.

What comes back is the API's JSON on success and a generic error otherwise: the API's own
error text, redirects, non-JSON bodies and oversized bodies are never passed on.
"""

from __future__ import annotations

import hmac
import ipaddress
import json
import logging
import math
import re
import time
from collections import OrderedDict, deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass

import httpx
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from incidentgpt.gateway.config import Settings

logger = logging.getLogger("incidentgpt.gateway")

GATEWAY_VERSION = "v1"
_UUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
_MAX_CLIENT_KEYS = 1024
_MAX_ACTOR_LENGTH = 200


# --------------------------------------------------------------------------- query rules

Validator = Callable[[str], str | None]


def _integer(low: int, high: int) -> Validator:
    def check(value: str) -> str | None:
        # Plain digits only: no sign, no decimal point, no whitespace, no encoding.
        if not (value.isascii() and value.isdigit() and len(value) <= 10):
            return None
        number = int(value)
        return str(number) if low <= number <= high else None

    return check


def _one_of(*allowed: str) -> Validator:
    return lambda value: value if value in allowed else None


@dataclass(frozen=True)
class Route:
    name: str
    pattern: re.Pattern[str]
    #: The only query parameters the route takes, in the order they are forwarded.
    query: Mapping[str, Validator]


ROUTES: tuple[Route, ...] = (
    Route("status", re.compile(r"/api/v1/status"), {}),
    Route(
        "incidents",
        re.compile(r"/api/v1/incidents"),
        {
            "limit": _integer(1, 200),
            "state": _one_of("active", "past", "all"),
            "dedupe": _one_of("true", "false"),
        },
    ),
    Route("incident", re.compile(rf"/api/v1/incidents/{_UUID}"), {}),
    # One incident's own numbers (Prometheus), read-only and with no query at all.
    Route("incident_metrics", re.compile(rf"/api/v1/incidents/{_UUID}/metrics"), {}),
    # Read-only telemetry views (Prometheus): nodes, cluster health, topology, resource usage.
    Route("infrastructure", re.compile(r"/api/v1/infrastructure"), {}),
    Route("resources", re.compile(r"/api/v1/metrics/resources"), {"minutes": _integer(1, 180)}),
    Route(
        "events",
        re.compile(rf"/api/v1/incidents/{_UUID}/events"),
        {"after": _integer(0, 2_000_000_000), "limit": _integer(1, 500)},
    ),
)


def match_route(scope: Mapping[str, object]) -> Route | None:
    """The approved route for this request's path, or None. Strict on purpose."""
    path = str(scope.get("path", ""))
    raw_path = scope.get("raw_path")
    target = raw_path if isinstance(raw_path, bytes) and raw_path else path.encode("utf-8", "replace")
    raw = target.split(b"?", 1)[0]
    # Nothing legitimate here is percent-encoded, has parameters, backslashes or NULs.
    if any(byte in raw for byte in (b"%", b";", b"\\", b"\x00")) or not path.isascii():
        return None
    return next((route for route in ROUTES if route.pattern.fullmatch(path)), None)


def parse_query(raw: bytes, route: Route) -> dict[str, str] | None:
    """The route's validated parameters, or None if anything is off."""
    if not raw:
        return {}
    try:
        text = raw.decode("ascii")
    except UnicodeDecodeError:
        return None
    if "%" in text or ";" in text:
        return None
    values: dict[str, str] = {}
    for part in text.split("&"):
        key, separator, value = part.partition("=")
        if not separator or key not in route.query or key in values:
            return None
        checked = route.query[key](value)
        if checked is None:
            return None
        values[key] = checked
    return values


def upstream_target(route: Route, path: str, values: Mapping[str, str]) -> str:
    """Path plus a query REBUILT from validated values, in a fixed order."""
    query = "&".join(f"{key}={values[key]}" for key in route.query if key in values)
    return f"{path}?{query}" if query else path


# --------------------------------------------------------------------------- limiting


class RateLimiter:
    """A token bucket per client key, with a bounded number of keys."""

    def __init__(self, burst: int, per_second: float, clock: Callable[[], float]) -> None:
        self._burst = float(burst)
        self._rate = per_second
        self._clock = clock
        self._buckets: OrderedDict[str, tuple[float, float]] = OrderedDict()

    def allow(self, key: str) -> tuple[bool, float]:
        now = self._clock()
        tokens, updated = self._buckets.pop(key, (self._burst, now))
        tokens = min(self._burst, tokens + (now - updated) * self._rate)
        allowed = tokens >= 1.0
        if allowed:
            tokens -= 1.0
        self._buckets[key] = (tokens, now)
        while len(self._buckets) > _MAX_CLIENT_KEYS:
            self._buckets.popitem(last=False)
        return allowed, 0.0 if allowed else (1.0 - tokens) / self._rate


class FailureTracker:
    """Locks a client out after too many failed authentications in a window."""

    def __init__(self, limit: int, window: float, clock: Callable[[], float]) -> None:
        self._limit = limit
        self._window = window
        self._clock = clock
        self._failures: OrderedDict[str, deque[float]] = OrderedDict()

    def _recent(self, key: str) -> deque[float]:
        recent = self._failures.get(key, deque())
        cutoff = self._clock() - self._window
        while recent and recent[0] <= cutoff:
            recent.popleft()
        return recent

    def locked(self, key: str) -> tuple[bool, float]:
        recent = self._recent(key)
        if len(recent) < self._limit:
            return False, 0.0
        return True, max(0.0, recent[0] + self._window - self._clock())

    def record(self, key: str) -> None:
        recent = self._recent(key)
        recent.append(self._clock())
        self._failures.pop(key, None)
        self._failures[key] = recent
        while len(self._failures) > _MAX_CLIENT_KEYS:
            self._failures.popitem(last=False)


def client_key(request: Request) -> str:
    """Who is calling, for limiting. Cloudflare sets CF-Connecting-IP; we only listen on
    loopback, so the only thing in front of us is the tunnel."""
    claimed = request.headers.get("cf-connecting-ip", "").strip()
    try:
        return str(ipaddress.ip_address(claimed))
    except ValueError:
        return request.client.host if request.client else "unknown"


# --------------------------------------------------------------------------- the app


def clean_actor(value: str | None) -> str | None:
    """The caller's claimed identity, for the API's audit trail. Printable ASCII, bounded."""
    if not value:
        return None
    printable = "".join(ch for ch in value if " " <= ch <= "~")
    return printable.strip()[:_MAX_ACTOR_LENGTH] or None


def has_valid_token(request: Request, tokens: tuple[str, ...]) -> bool:
    scheme, _, credential = request.headers.get("authorization", "").partition(" ")
    candidate = credential.strip()
    if scheme.lower() != "bearer" or not candidate:
        return False
    matched = False
    for token in tokens:  # every token is compared, so timing does not reveal which matched
        matched |= hmac.compare_digest(candidate.encode(), token.encode())
    return matched


def _headers(extra: Mapping[str, str] | None = None) -> dict[str, str]:
    headers = {
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        # Lets the frontend tell a gateway error from an error page the tunnel itself served.
        "X-IncidentGPT-Gateway": GATEWAY_VERSION,
    }
    headers.update(extra or {})
    return headers


def _error(status: int, detail: str, extra: Mapping[str, str] | None = None) -> Response:
    return JSONResponse({"detail": detail}, status_code=status, headers=_headers(extra))


def _retry_after(seconds: float) -> dict[str, str]:
    return {"Retry-After": str(max(1, math.ceil(seconds)))}


_UPSTREAM_ERRORS = {
    404: (404, "not found"),
    422: (400, "invalid request"),
    503: (503, "backend unavailable"),
}


class Gateway:
    def __init__(
        self,
        settings: Settings,
        transport: httpx.AsyncBaseTransport | None,
        clock: Callable[[], float],
    ) -> None:
        self._settings = settings
        self._transport = transport
        self._limiter = RateLimiter(settings.burst, settings.per_second, clock)
        self._failures = FailureTracker(settings.max_failures, settings.failure_window_seconds, clock)
        self._client: httpx.AsyncClient | None = None

    def _upstream(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self._settings.upstream_url,
                transport=self._transport,
                timeout=self._settings.upstream_timeout_seconds,
                follow_redirects=False,  # a redirect is never followed, only refused
                trust_env=False,  # no proxy settings from the environment
            )
        return self._client

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] == "lifespan":
            await self._lifespan(receive, send)
            return
        if scope["type"] != "http":
            return
        response = await self._handle(Request(scope, receive))
        await response(scope, receive, send)

    async def _lifespan(self, receive, send) -> None:
        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                self._upstream()
                await send({"type": "lifespan.startup.complete"})
            elif message["type"] == "lifespan.shutdown":
                if self._client is not None:
                    await self._client.aclose()
                await send({"type": "lifespan.shutdown.complete"})
                return

    async def _handle(self, request: Request) -> Response:
        key = client_key(request)
        allowed, wait = self._limiter.allow(key)
        if not allowed:
            return _error(429, "too many requests", _retry_after(wait))
        locked, wait = self._failures.locked(key)
        if locked:
            return _error(429, "too many failed attempts", _retry_after(wait))

        if not has_valid_token(request, self._settings.tokens):
            self._failures.record(key)
            return _error(401, "invalid or missing credentials", {"WWW-Authenticate": "Bearer"})

        route = match_route(request.scope)
        if route is None:
            logger.info("blocked %s (not an approved route)", request.method)
            return _error(404, "not found")
        if request.method != "GET":
            logger.info("refused %s on %s", request.method, route.name)
            return _error(405, "method not allowed", {"Allow": "GET"})
        values = parse_query(request.scope.get("query_string", b""), route)
        if values is None:
            return _error(400, "invalid query")

        response = await self._forward(route, request, values)
        logger.info("%s -> %d", route.name, response.status_code)
        return response

    async def _forward(self, route: Route, request: Request, values: Mapping[str, str]) -> Response:
        headers = {
            "Authorization": f"Bearer {self._settings.upstream_token}",
            "Accept": "application/json",
        }
        actor = clean_actor(request.headers.get("x-incidentgpt-actor"))
        if actor:
            headers["X-IncidentGPT-Actor"] = actor

        client = self._upstream()
        target = upstream_target(route, request.scope["path"], values)
        try:
            upstream = await client.send(
                client.build_request("GET", target, headers=headers), stream=True
            )
        except httpx.TimeoutException:
            return _error(504, "backend timed out")
        except httpx.HTTPError:
            return _error(502, "backend unreachable")

        try:
            if upstream.status_code != 200:
                status, detail = _UPSTREAM_ERRORS.get(upstream.status_code, (502, "backend error"))
                return _error(status, detail)
            body = await self._read(upstream)
        except httpx.TimeoutException:
            return _error(504, "backend timed out")
        except httpx.HTTPError:
            return _error(502, "backend unreachable")
        finally:
            await upstream.aclose()

        if body is None:
            return _error(502, "backend error")
        return Response(body, status_code=200, media_type="application/json", headers=_headers())

    async def _read(self, upstream: httpx.Response) -> bytes | None:
        """The body, only if it is JSON and not larger than the limit."""
        limit = self._settings.max_response_bytes
        media_type = upstream.headers.get("content-type", "").split(";")[0].strip().lower()
        declared = upstream.headers.get("content-length", "")
        if media_type != "application/json" or (declared.isdigit() and int(declared) > limit):
            return None
        chunks: list[bytes] = []
        size = 0
        async for chunk in upstream.aiter_bytes():
            size += len(chunk)
            if size > limit:
                return None
            chunks.append(chunk)
        body = b"".join(chunks)
        try:
            json.loads(body)
        except ValueError:
            return None
        return body


def create_app(
    settings: Settings,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> Gateway:
    """Build the gateway. Refuses (ConfigError) rather than start unprotected."""
    settings.validate()
    return Gateway(settings, transport, clock)
