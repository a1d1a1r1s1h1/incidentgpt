"""The restricted gateway that a public tunnel exposes (incidentgpt.gateway).

It runs on the operator's machine in front of the IncidentGPT API. Everything it must
never do is tested here first: let an unauthenticated caller learn anything, reach any
route but the four approved read routes, forward a write, pass a raw query string on,
or leak either token. The upstream is a mock transport, so no network is used.
"""

from __future__ import annotations

import json

import httpx
import pytest
from incidentgpt.gateway import app as gateway_app
from incidentgpt.gateway import config
from starlette.testclient import TestClient

GATEWAY_TOKEN = "g" * 48
OLD_GATEWAY_TOKEN = "o" * 48
UPSTREAM_TOKEN = "u" * 48
INCIDENT = "f40186c7-b18a-44cc-a23d-e1df155be8a3"
AUTH = {"Authorization": f"Bearer {GATEWAY_TOKEN}"}


class Upstream:
    """A stand-in for the IncidentGPT API that records what it was asked."""

    def __init__(self, handler=None):
        self.requests: list[httpx.Request] = []
        self._handler = handler or self._ok

    @staticmethod
    def _ok(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"path": request.url.path, "ok": True})

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self._handler(request)

    @property
    def called(self) -> bool:
        return bool(self.requests)


def make_settings(**overrides) -> config.Settings:
    values = {
        "tokens": (GATEWAY_TOKEN,),
        "upstream_url": "http://127.0.0.1:8000",
        "upstream_token": UPSTREAM_TOKEN,
    }
    values.update(overrides)
    return config.Settings(**values)


def client_for(upstream: Upstream, **settings) -> TestClient:
    app = gateway_app.create_app(make_settings(**settings), transport=httpx.MockTransport(upstream))
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def upstream() -> Upstream:
    return Upstream()


@pytest.fixture
def client(upstream: Upstream) -> TestClient:
    with client_for(upstream) as test_client:
        yield test_client


# --------------------------------------------------------------------------- config


class TestSettings:
    def test_reads_tokens_and_upstream_from_the_environment(self):
        settings = config.Settings.from_env(
            {
                "INCIDENTGPT_GATEWAY_TOKENS": f"{GATEWAY_TOKEN}, {OLD_GATEWAY_TOKEN}",
                "INCIDENTGPT_UPSTREAM_TOKEN": UPSTREAM_TOKEN,
            }
        )
        assert settings.tokens == (GATEWAY_TOKEN, OLD_GATEWAY_TOKEN)
        assert settings.upstream_url == "http://127.0.0.1:8000"
        assert settings.upstream_token == UPSTREAM_TOKEN

    def test_fails_closed_without_a_gateway_token(self):
        with pytest.raises(config.ConfigError, match="INCIDENTGPT_GATEWAY_TOKENS"):
            config.Settings.from_env({"INCIDENTGPT_UPSTREAM_TOKEN": UPSTREAM_TOKEN})

    def test_refuses_a_short_gateway_token(self):
        with pytest.raises(config.ConfigError, match="at least 32"):
            config.Settings.from_env(
                {"INCIDENTGPT_GATEWAY_TOKENS": "short", "INCIDENTGPT_UPSTREAM_TOKEN": UPSTREAM_TOKEN}
            )

    def test_fails_closed_without_the_upstream_token(self):
        with pytest.raises(config.ConfigError, match="INCIDENTGPT_UPSTREAM_TOKEN"):
            config.Settings.from_env({"INCIDENTGPT_GATEWAY_TOKENS": GATEWAY_TOKEN})

    def test_the_two_tokens_must_differ(self):
        # If they matched, a leaked tunnel token would also be the API's own service token.
        with pytest.raises(config.ConfigError, match="must differ"):
            config.Settings.from_env(
                {"INCIDENTGPT_GATEWAY_TOKENS": UPSTREAM_TOKEN, "INCIDENTGPT_UPSTREAM_TOKEN": UPSTREAM_TOKEN}
            )

    @pytest.mark.parametrize(
        "url",
        ["http://example.com:8000", "https://api.internal.example", "http://10.0.0.5:8000", "ftp://127.0.0.1"],
    )
    def test_the_upstream_must_be_this_machine(self, url):
        with pytest.raises(config.ConfigError, match="upstream"):
            config.Settings.from_env(
                {
                    "INCIDENTGPT_GATEWAY_TOKENS": GATEWAY_TOKEN,
                    "INCIDENTGPT_UPSTREAM_TOKEN": UPSTREAM_TOKEN,
                    "INCIDENTGPT_UPSTREAM_URL": url,
                }
            )

    @pytest.mark.parametrize("url", ["http://127.0.0.1:8000", "http://localhost:8000", "http://[::1]:8000"])
    def test_loopback_upstreams_are_fine(self, url):
        settings = config.Settings.from_env(
            {
                "INCIDENTGPT_GATEWAY_TOKENS": GATEWAY_TOKEN,
                "INCIDENTGPT_UPSTREAM_TOKEN": UPSTREAM_TOKEN,
                "INCIDENTGPT_UPSTREAM_URL": url,
            }
        )
        assert settings.upstream_url == url

    def test_creating_the_app_without_tokens_is_refused(self):
        with pytest.raises(config.ConfigError):
            gateway_app.create_app(make_settings(tokens=()))


# --------------------------------------------------------------------------- authentication


ALL_PATHS = [
    "/api/v1/status",
    "/api/v1/incidents",
    f"/api/v1/incidents/{INCIDENT}",
    f"/api/v1/incidents/{INCIDENT}/events",
    f"/api/v1/incidents/{INCIDENT}/metrics",
    "/internal/snapshot/anything",
    "/ui",
    "/docs",
    "/openapi.json",
    "/",
    "/does-not-exist",
]


class TestAuthentication:
    @pytest.mark.parametrize("path", ALL_PATHS)
    def test_no_credentials_is_401_everywhere_so_no_path_is_revealed(self, client, upstream, path):
        response = client.get(path)
        assert response.status_code == 401
        assert response.headers["www-authenticate"].lower().startswith("bearer")
        assert upstream.called is False

    @pytest.mark.parametrize(
        "headers",
        [
            {"Authorization": "Bearer wrong-token-wrong-token-wrong-token-xx"},
            {"Authorization": f"Basic {GATEWAY_TOKEN}"},
            {"Authorization": GATEWAY_TOKEN},
            {"Authorization": "Bearer "},
            {"Authorization": f"bearer {UPSTREAM_TOKEN}"},  # the upstream token is not a gateway token
            {"X-API-Key": GATEWAY_TOKEN},
            {"Cookie": f"token={GATEWAY_TOKEN}"},
        ],
    )
    def test_a_wrong_or_misplaced_credential_is_401(self, client, upstream, headers):
        assert client.get("/api/v1/status", headers=headers).status_code == 401
        assert upstream.called is False

    def test_a_token_in_the_query_string_is_not_a_credential(self, client, upstream):
        assert client.get(f"/api/v1/status?token={GATEWAY_TOKEN}").status_code == 401
        assert upstream.called is False

    def test_the_401_does_not_say_which_part_was_wrong(self, client):
        for headers in ({}, {"Authorization": "Bearer nope"}):
            body = client.get("/api/v1/status", headers=headers).json()
            assert body == {"detail": "invalid or missing credentials"}

    def test_a_valid_token_is_let_through(self, client, upstream):
        assert client.get("/api/v1/status", headers=AUTH).status_code == 200
        assert upstream.called is True

    def test_a_previous_token_still_works_during_rotation_and_the_scheme_is_case_insensitive(self, upstream):
        with client_for(upstream, tokens=(GATEWAY_TOKEN, OLD_GATEWAY_TOKEN)) as client:
            old = {"Authorization": f"bearer {OLD_GATEWAY_TOKEN}"}
            assert client.get("/api/v1/status", headers=old).status_code == 200


# --------------------------------------------------------------------------- the allowlist


class TestApprovedRoutes:
    def test_status(self, client, upstream):
        assert client.get("/api/v1/status", headers=AUTH).status_code == 200
        assert upstream.requests[0].url.path == "/api/v1/status"

    def test_incident_list_with_canonical_query(self, client, upstream):
        response = client.get("/api/v1/incidents?dedupe=true&state=active&limit=20", headers=AUTH)
        assert response.status_code == 200
        # Rebuilt from the validated values in a fixed order, never copied from the request.
        assert str(upstream.requests[0].url) == "http://127.0.0.1:8000/api/v1/incidents?limit=20&state=active&dedupe=true"

    def test_incident_list_without_a_query(self, client, upstream):
        assert client.get("/api/v1/incidents", headers=AUTH).status_code == 200
        assert upstream.requests[0].url.path == "/api/v1/incidents"
        assert upstream.requests[0].url.query == b""

    def test_one_incident(self, client, upstream):
        assert client.get(f"/api/v1/incidents/{INCIDENT}", headers=AUTH).status_code == 200
        assert upstream.requests[0].url.path == f"/api/v1/incidents/{INCIDENT}"

    def test_its_events(self, client, upstream):
        response = client.get(f"/api/v1/incidents/{INCIDENT}/events?after=5&limit=100", headers=AUTH)
        assert response.status_code == 200
        assert str(upstream.requests[0].url).endswith(f"/api/v1/incidents/{INCIDENT}/events?after=5&limit=100")

    def test_its_metrics_which_take_no_query(self, client, upstream):
        assert client.get(f"/api/v1/incidents/{INCIDENT}/metrics", headers=AUTH).status_code == 200
        assert upstream.requests[0].url.path == f"/api/v1/incidents/{INCIDENT}/metrics"
        assert upstream.requests[0].url.query == b""
        # No parameter is accepted, so none can be smuggled through to the API.
        assert client.get(f"/api/v1/incidents/{INCIDENT}/metrics?minutes=5", headers=AUTH).status_code == 400
        assert len(upstream.requests) == 1

    def test_infrastructure(self, client, upstream):
        assert client.get("/api/v1/infrastructure", headers=AUTH).status_code == 200
        assert upstream.requests[0].url.path == "/api/v1/infrastructure"
        assert upstream.requests[0].url.query == b""

    def test_resource_metrics_with_and_without_a_window(self, client, upstream):
        assert client.get("/api/v1/metrics/resources", headers=AUTH).status_code == 200
        assert client.get("/api/v1/metrics/resources?minutes=60", headers=AUTH).status_code == 200
        assert upstream.requests[0].url.path == "/api/v1/metrics/resources"
        assert upstream.requests[0].url.query == b""
        assert upstream.requests[1].url.query == b"minutes=60"

    def test_the_response_body_is_passed_through_unchanged(self):
        payload = {"items": [{"incident_id": INCIDENT}], "counts": {"active": 1, "past": 80}}
        upstream = Upstream(lambda request: httpx.Response(200, json=payload))
        with client_for(upstream) as client:
            assert client.get("/api/v1/incidents", headers=AUTH).json() == payload


BLOCKED_PATHS = [
    "/internal/snapshot/f40186c7-b18a-44cc-a23d-e1df155be8a3",
    "/internal/",
    "/internal",
    "/ui",
    "/ui/",
    "/login",
    "/logout",
    "/health",
    "/docs",
    "/redoc",
    "/openapi.json",
    "/",
    "/api",
    "/api/",
    "/api/v1",
    "/api/v1/",
    "/api/v2/status",
    "/api/v1/status/",
    "/api/v1/incidents/",
    "/api/v1/incidents/not-a-uuid",
    f"/api/v1/incidents/{INCIDENT}/",
    f"/api/v1/incidents/{INCIDENT}/other",
    f"/api/v1/incidents/{INCIDENT}/approve",
    f"/api/v1/incidents/{INCIDENT}/reject",
    f"/api/v1/incidents/{INCIDENT}/remediate",
    f"/api/v1/incidents/{INCIDENT}/events/1",
    "/api/v1/admin",
    "/api/v1/infrastructure/",
    "/api/v1/infrastructure/nodes",
    "/api/v1/metrics",
    "/api/v1/metrics/",
    "/api/v1/metrics/resources/",
    "/api/v1/metrics/other",
    "/api/v1/query",
    "/api/v1/../internal/snapshot/x",
    "//api/v1/status",
    "/api/v1//status",
    "/api/v1/incidents/%2e%2e/status",
    "/api/v1/status%2f..%2f..%2finternal",
    "/API/V1/status",
    "/api/v1/status;x=1",
    "/api/v1/status%00",
    f"/ui/incident/{INCIDENT}",
    f"/incidents/{INCIDENT}/approve",
    "/metrics",
    "/proxy/http://169.254.169.254/",
]


class TestEverythingElseIsBlocked:
    @pytest.mark.parametrize("path", BLOCKED_PATHS)
    def test_an_authenticated_caller_still_cannot_reach_it(self, client, upstream, path):
        response = client.get(path, headers=AUTH)
        assert response.status_code == 404, path
        assert response.json() == {"detail": "not found"}
        assert upstream.called is False

    @pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
    @pytest.mark.parametrize(
        "path",
        [
            "/api/v1/status",
            "/api/v1/incidents",
            f"/api/v1/incidents/{INCIDENT}",
            f"/api/v1/incidents/{INCIDENT}/metrics",
            "/api/v1/infrastructure",
            "/api/v1/metrics/resources",
        ],
    )
    def test_writes_to_an_approved_route_are_405(self, client, upstream, method, path):
        response = client.request(method, path, headers=AUTH, json={"x": 1})
        assert response.status_code == 405
        assert response.headers["allow"] == "GET"
        assert upstream.called is False

    @pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"])
    def test_any_non_get_to_any_other_path_is_404(self, client, upstream, method):
        for path in ("/internal/snapshot/x", f"/api/v1/incidents/{INCIDENT}/approve", "/ui"):
            assert client.request(method, path, headers=AUTH).status_code == 404
        assert upstream.called is False

    def test_options_and_head_on_an_approved_route_are_405_and_there_is_no_cors(self, client, upstream):
        for method in ("OPTIONS", "HEAD"):
            response = client.request(method, "/api/v1/status", headers=AUTH)
            assert response.status_code == 405
            assert "access-control-allow-origin" not in response.headers
        assert upstream.called is False


# --------------------------------------------------------------------------- query validation


class TestQueryValidation:
    @pytest.mark.parametrize(
        "query",
        [
            "limit=0",
            "limit=201",
            "limit=-1",
            "limit=abc",
            "limit=",
            "limit=1.5",
            "limit=%31",  # even an encoded digit: only plain values are accepted
            "state=resolved",
            "state=ALL",
            "state=",
            "dedupe=yes",
            "dedupe=1",
            "dedupe=",
            "foo=bar",
            "token=anything",
            "limit=10&limit=20",
            "limit=10&foo=bar",
            "limit=10&state=all%26x=1",
            "limit=10;state=all",
        ],
    )
    def test_a_bad_list_query_is_400_and_never_reaches_the_api(self, client, upstream, query):
        response = client.get(f"/api/v1/incidents?{query}", headers=AUTH)
        assert response.status_code == 400, query
        assert upstream.called is False

    @pytest.mark.parametrize("query", ["after=-1", "after=x", "limit=0", "limit=501", "state=all", "foo=1", "after=1&after=2"])
    def test_a_bad_events_query_is_400(self, client, upstream, query):
        assert client.get(f"/api/v1/incidents/{INCIDENT}/events?{query}", headers=AUTH).status_code == 400
        assert upstream.called is False

    @pytest.mark.parametrize("query", ["limit=1", "limit=200", "state=all", "state=past", "dedupe=false", "limit=50&state=all&dedupe=true"])
    def test_good_list_queries_pass(self, client, query):
        assert client.get(f"/api/v1/incidents?{query}", headers=AUTH).status_code == 200

    @pytest.mark.parametrize("query", ["minutes=0", "minutes=181", "minutes=-1", "minutes=x", "minutes=", "limit=5", "minutes=5&minutes=6", "minutes=%35"])
    def test_a_bad_metrics_query_is_400(self, client, upstream, query):
        assert client.get(f"/api/v1/metrics/resources?{query}", headers=AUTH).status_code == 400
        assert upstream.called is False

    @pytest.mark.parametrize("path", ["/api/v1/status", "/api/v1/infrastructure", f"/api/v1/incidents/{INCIDENT}"])
    def test_routes_that_take_no_query_refuse_one(self, client, upstream, path):
        assert client.get(f"{path}?limit=5", headers=AUTH).status_code == 400
        assert upstream.called is False

    def test_the_raw_query_string_is_never_forwarded(self, client, upstream):
        client.get("/api/v1/incidents?limit=10", headers=AUTH)
        assert upstream.requests[0].url.query == b"limit=10"


# --------------------------------------------------------------------------- what is sent upstream


class TestWhatTheUpstreamSees:
    def test_it_gets_its_own_token_and_never_the_callers(self, client, upstream):
        client.get("/api/v1/status", headers={**AUTH, "Cookie": "session=abc", "X-Forwarded-For": "1.2.3.4"})
        sent = upstream.requests[0].headers
        assert sent["authorization"] == f"Bearer {UPSTREAM_TOKEN}"
        assert GATEWAY_TOKEN not in json.dumps(dict(sent))
        assert "cookie" not in sent
        assert "x-forwarded-for" not in sent
        assert sent["accept"] == "application/json"

    def test_it_is_only_ever_a_get(self, client, upstream):
        client.get("/api/v1/status", headers=AUTH)
        assert upstream.requests[0].method == "GET"

    def test_the_actor_claim_is_cleaned_and_bounded(self, client, upstream):
        client.get("/api/v1/status", headers={**AUTH, "X-IncidentGPT-Actor": "op\terator@x.com " + "a" * 400})
        actor = upstream.requests[0].headers["x-incidentgpt-actor"]
        assert "\t" not in actor and len(actor) <= 200 and actor.startswith("operator@x.com")

    def test_no_actor_header_means_none_is_sent(self, client, upstream):
        client.get("/api/v1/status", headers=AUTH)
        assert "x-incidentgpt-actor" not in upstream.requests[0].headers


# --------------------------------------------------------------------------- what comes back


class TestWhatComesBack:
    def test_responses_are_not_cacheable_and_carry_the_gateway_marker(self, client):
        response = client.get("/api/v1/status", headers=AUTH)
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["x-incidentgpt-gateway"] == "v1"
        assert response.headers["referrer-policy"] == "no-referrer"

    def test_even_errors_carry_the_marker_so_a_gateway_error_is_not_mistaken_for_a_tunnel_error(self, client):
        for response in (client.get("/api/v1/status"), client.get("/nope", headers=AUTH)):
            assert response.headers["x-incidentgpt-gateway"] == "v1"
            assert response.headers["cache-control"] == "no-store"

    @pytest.mark.parametrize(
        ("upstream_status", "expected"),
        [(404, 404), (401, 502), (403, 502), (422, 400), (500, 502), (502, 502), (503, 503), (504, 502), (418, 502)],
    )
    def test_upstream_errors_become_generic_ones(self, upstream_status, expected):
        upstream = Upstream(lambda request: httpx.Response(upstream_status, json={"detail": "secret detail"}))
        with client_for(upstream) as client:
            response = client.get(f"/api/v1/incidents/{INCIDENT}", headers=AUTH)
        assert response.status_code == expected
        assert "secret detail" not in response.text
        assert UPSTREAM_TOKEN not in response.text

    def test_an_unreachable_api_is_502_with_a_plain_message(self):
        def boom(request):
            raise httpx.ConnectError("refused")

        with client_for(Upstream(boom)) as client:
            response = client.get("/api/v1/status", headers=AUTH)
        assert response.status_code == 502
        assert response.json() == {"detail": "backend unreachable"}

    def test_a_slow_api_is_504(self):
        def slow(request):
            raise httpx.ReadTimeout("too slow")

        with client_for(Upstream(slow)) as client:
            response = client.get("/api/v1/status", headers=AUTH)
        assert response.status_code == 504
        assert response.json() == {"detail": "backend timed out"}

    def test_something_that_is_not_json_is_not_passed_on(self):
        upstream = Upstream(lambda request: httpx.Response(200, text="<html>login</html>", headers={"content-type": "text/html"}))
        with client_for(upstream) as client:
            response = client.get("/api/v1/status", headers=AUTH)
        assert response.status_code == 502
        assert "login" not in response.text

    def test_a_redirect_is_not_followed(self):
        upstream = Upstream(lambda request: httpx.Response(302, headers={"location": "http://evil.example/"}))
        with client_for(upstream) as client:
            response = client.get("/api/v1/status", headers=AUTH)
        assert response.status_code == 502
        assert len(upstream.requests) == 1
        assert "evil" not in response.text and "location" not in response.headers

    def test_an_oversized_response_is_refused(self):
        upstream = Upstream(lambda request: httpx.Response(200, json={"blob": "x" * 5000}))
        with client_for(upstream, max_response_bytes=1000) as client:
            assert client.get("/api/v1/incidents", headers=AUTH).status_code == 502

    def test_neither_token_ever_appears_in_any_response(self, client):
        for path in ALL_PATHS + BLOCKED_PATHS[:5]:
            for headers in ({}, AUTH):
                response = client.get(path, headers=headers)
                blob = response.text + json.dumps(dict(response.headers))
                assert UPSTREAM_TOKEN not in blob
                if not headers:
                    assert GATEWAY_TOKEN not in blob


# --------------------------------------------------------------------------- rate limiting


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class TestRateLimiting:
    def test_a_burst_over_the_allowance_is_429_then_recovers(self, upstream):
        clock = FakeClock()
        app = gateway_app.create_app(
            make_settings(burst=3, per_second=1.0),
            transport=httpx.MockTransport(upstream),
            clock=clock,
        )
        with TestClient(app) as client:
            assert [client.get("/api/v1/status", headers=AUTH).status_code for _ in range(3)] == [200, 200, 200]
            limited = client.get("/api/v1/status", headers=AUTH)
            assert limited.status_code == 429
            assert int(limited.headers["retry-after"]) >= 1
            clock.now += 5
            assert client.get("/api/v1/status", headers=AUTH).status_code == 200

    def test_repeated_bad_tokens_are_locked_out_even_for_a_good_token(self, upstream):
        clock = FakeClock()
        app = gateway_app.create_app(
            make_settings(burst=1000, per_second=1000.0, max_failures=5, failure_window_seconds=60),
            transport=httpx.MockTransport(upstream),
            clock=clock,
        )
        with TestClient(app) as client:
            for _ in range(5):
                assert client.get("/api/v1/status", headers={"Authorization": "Bearer nope"}).status_code == 401
            assert client.get("/api/v1/status", headers={"Authorization": "Bearer nope"}).status_code == 429
            assert client.get("/api/v1/status", headers=AUTH).status_code == 429
            assert upstream.called is False
            clock.now += 61
            assert client.get("/api/v1/status", headers=AUTH).status_code == 200


# --------------------------------------------------------------------------- the command line


class TestServeRefusesToBeExposedByAccident:
    @pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.168.1.20", "example.com"])
    def test_it_only_binds_the_loopback_interface(self, host):
        from incidentgpt.gateway import __main__ as cli

        with pytest.raises(config.ConfigError, match="loopback"):
            cli.check_bind_host(host)

    @pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "::1"])
    def test_loopback_is_fine(self, host):
        from incidentgpt.gateway import __main__ as cli

        cli.check_bind_host(host)
