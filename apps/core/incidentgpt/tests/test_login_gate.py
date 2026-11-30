"""The console's login gate and login pages, over HTTP.

These run against a small stand-in app that installs the gate with the
same `login.install()` that production calls. The real app can't be
imported in a unit test (it loads a kubeconfig at import time), so the
exemptions -- the Watcher, the alert webhook and the evaluation harness
must keep working without a browser session -- are asserted here on the
shared gate and re-checked live after each deploy.
"""
import pytest
from fastapi import FastAPI
from fastapi.responses import HTMLResponse, PlainTextResponse
from fastapi.testclient import TestClient
from incidentgpt.api import auth, login

USER = "operator"
PASSWORD = "correct-horse-battery"


@pytest.fixture(autouse=True)
def configured(monkeypatch):
    monkeypatch.setenv("INCIDENTGPT_OPERATOR_USER", USER)
    monkeypatch.setenv("INCIDENTGPT_OPERATOR_PASSWORD", PASSWORD)
    monkeypatch.setenv("INCIDENTGPT_SESSION_SECRET", "0123456789abcdef-secret")
    monkeypatch.setattr(auth, "FAILURE_DELAY_SECONDS", 0)


@pytest.fixture
def client():
    app = FastAPI()

    @app.get("/", response_class=HTMLResponse)
    def home():
        return "home"

    @app.get("/ui", response_class=HTMLResponse)
    def incidents():
        return "incident list"

    @app.get("/docs-like")
    def other():
        return PlainTextResponse("other")

    @app.post("/ui/incidents/x/remediation/approve")
    def approve():
        return PlainTextResponse("approved")

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.post("/internal/incidents/trigger")
    def trigger():
        return {"results": []}

    @app.get("/whoami")
    def whoami():
        # A plain (sync) route, like the console's approve/reject routes: it runs in a worker thread.
        return PlainTextResponse(str(auth.current_operator()))

    @app.get("/api/v1/ping")
    def api_ping():
        return {"ok": True}

    @app.get("/api/v10/ping")
    def lookalike():
        return {"ok": True}

    @app.get("/api")
    def api_root():
        return {"ok": True}

    login.install(app)
    return TestClient(app, follow_redirects=False)


def sign_in(client, **overrides):
    data = {"username": USER, "password": PASSWORD, "next": "/"}
    data.update(overrides)
    return client.post("/login", data=data)


# --- the gate ---------------------------------------------------------


def test_a_browser_page_without_a_session_goes_to_login(client):
    response = client.get("/ui")
    assert response.status_code == 303
    assert response.headers["location"] == "/login?next=%2Fui"


def test_the_requested_path_and_query_are_kept_for_after_login(client):
    response = client.get("/ui?limit=5")
    assert response.headers["location"] == "/login?next=%2Fui%3Flimit%3D5"


def test_an_unauthenticated_form_post_goes_to_login_without_a_next(client):
    # A POST-only URL is no use as a post-login landing page.
    response = client.post("/ui/incidents/x/remediation/approve", data={"actor": "me"})
    assert response.status_code == 303
    assert response.headers["location"] == "/login"


@pytest.mark.parametrize("path", ["/health"])
def test_health_needs_no_session(client, path):
    assert client.get(path).status_code == 200


def test_internal_endpoints_need_no_session(client):
    # The Watcher, the Alertmanager webhook receiver and the evaluation
    # harness post here and cannot do a browser login. (They authenticate
    # with the shared internal token instead: api/internal_auth.py.)
    assert client.post("/internal/incidents/trigger", json={}).status_code == 200


# --- who is signed in, for the audit trail (Task 24) -------------------------------------------------------------
#
# The approve and reject forms take the approver's name from a text field, so the audit trail recorded whatever
# was typed. The gate knows who really signed in; it hands that to the routes so the trail can record both.


def test_the_gate_tells_a_route_who_is_signed_in(client):
    assert sign_in(client).status_code == 303

    assert client.get("/whoami").text == USER


def test_the_signed_in_account_is_not_remembered_after_the_request(client):
    sign_in(client)
    client.get("/whoami")

    assert auth.current_operator() is None  # nothing leaks into the next request on the same worker


def test_one_operators_request_does_not_leak_into_the_next_visitors(client):
    sign_in(client)
    client.get("/whoami")
    client.cookies.clear()

    assert client.get("/whoami").status_code == 303  # signed out: the gate, not a stale identity, answers


def test_the_json_api_is_not_behind_the_browser_login(client):
    # /api/v1 authenticates with its own service token (the frontend's
    # server cannot do a cookie login); the session gate must not turn
    # its callers away. Its own auth is covered in test_service_auth.
    assert client.get("/api/v1/ping").status_code == 200


@pytest.mark.parametrize("path", ["/api", "/api/v10/ping"])
def test_lookalikes_of_the_api_prefix_stay_gated(client, path):
    assert client.get(path).status_code == 303


def test_every_other_route_is_gated_by_default(client):
    assert client.get("/docs-like").status_code == 303


def test_a_valid_session_reaches_the_page(client):
    assert sign_in(client).status_code == 303
    assert client.get("/ui").text == "incident list"


def test_a_valid_session_can_post_a_form(client):
    sign_in(client)
    response = client.post("/ui/incidents/x/remediation/approve", data={"actor": "me"})
    assert response.status_code == 200


def test_an_expired_session_goes_back_to_login(client, monkeypatch):
    sign_in(client)
    monkeypatch.setattr(auth.time, "time", lambda: 10**10)
    assert client.get("/ui").status_code == 303


def test_a_forged_cookie_is_not_a_session(client):
    client.cookies.set(login.SESSION_COOKIE, "ZmFrZXwxOTk5OTk5OTk5OQ.deadbeef")
    assert client.get("/ui").status_code == 303


# --- the login page ---------------------------------------------------


def test_the_login_page_renders_a_form(client):
    response = client.get("/login")
    assert response.status_code == 200
    body = response.text
    assert 'name="username"' in body
    assert 'name="password"' in body
    assert 'type="password"' in body
    assert 'action="/login"' in body


def test_the_login_page_carries_the_destination_through(client):
    body = client.get("/login?next=/ui/incidents/abc").text
    assert 'name="next" value="/ui/incidents/abc"' in body


def test_the_login_page_never_echoes_an_unsafe_destination(client):
    body = client.get("/login?next=//evil.example").text
    assert "evil.example" not in body


def test_a_signed_in_visitor_to_login_is_sent_on(client):
    sign_in(client)
    response = client.get("/login")
    assert response.status_code == 303
    assert response.headers["location"] == "/"


# --- signing in -------------------------------------------------------


def test_good_credentials_set_a_hardened_session_cookie(client):
    response = sign_in(client)
    assert response.status_code == 303
    cookie = response.headers["set-cookie"].lower()
    assert f"{login.SESSION_COOKIE}=" in cookie
    assert "httponly" in cookie
    assert "samesite=lax" in cookie
    assert "max-age=" in cookie


def test_good_credentials_go_to_the_requested_page(client):
    response = sign_in(client, next="/ui/incidents/abc")
    assert response.headers["location"] == "/ui/incidents/abc"


@pytest.mark.parametrize("target", ["//evil.example", "https://evil.example", "/\\evil.example"])
def test_a_login_cannot_be_used_as_an_open_redirect(client, target):
    response = sign_in(client, next=target)
    assert response.headers["location"] == "/"


def test_wrong_credentials_are_refused_without_a_cookie(client):
    response = sign_in(client, password="wrong")
    assert response.status_code == 401
    assert "set-cookie" not in response.headers
    assert "not recognised" in response.text.lower()


def test_the_refusal_does_not_say_which_field_was_wrong(client):
    bad_user = sign_in(client, username="nobody").text
    bad_password = sign_in(client, password="wrong").text
    assert "not recognised" in bad_user.lower()
    assert "not recognised" in bad_password.lower()
    assert "unknown user" not in bad_user.lower()
    assert "incorrect password" not in bad_password.lower()


def test_a_refused_login_keeps_the_destination_and_the_username(client):
    body = sign_in(client, password="wrong", next="/ui/incidents/abc").text
    assert 'name="next" value="/ui/incidents/abc"' in body
    assert f'value="{USER}"' in body


def test_the_password_is_never_echoed_back(client):
    assert "wrong-secret-value" not in sign_in(client, password="wrong-secret-value").text


def test_a_failed_login_waits_before_answering(client, monkeypatch):
    waited = []

    async def fake_sleep(seconds):
        waited.append(seconds)

    monkeypatch.setattr(login.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(auth, "FAILURE_DELAY_SECONDS", 0.5)
    sign_in(client, password="wrong")
    assert waited == [0.5]


# --- not configured: closed, and says so ------------------------------


@pytest.fixture
def unconfigured(monkeypatch):
    for name in (
        "INCIDENTGPT_OPERATOR_USER",
        "INCIDENTGPT_OPERATOR_PASSWORD",
        "INCIDENTGPT_SESSION_SECRET",
    ):
        monkeypatch.delenv(name, raising=False)


def test_without_configuration_nobody_can_sign_in(client, unconfigured):
    response = sign_in(client)
    assert response.status_code == 503
    assert "set-cookie" not in response.headers
    assert "not configured" in response.text.lower()


def test_without_configuration_the_console_stays_closed(client, unconfigured):
    assert client.get("/ui").status_code == 303


def test_without_configuration_the_exempt_routes_still_work(client, unconfigured):
    assert client.get("/health").status_code == 200
    assert client.post("/internal/incidents/trigger", json={}).status_code == 200


# --- signing out ------------------------------------------------------


def test_signing_out_ends_the_session(client):
    sign_in(client)
    assert client.get("/ui").status_code == 200
    response = client.post("/logout")
    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    assert client.get("/ui").status_code == 303


def test_signing_out_without_a_session_is_harmless(client):
    response = client.post("/logout")
    assert response.status_code == 303
    assert response.headers["location"] == "/login"
