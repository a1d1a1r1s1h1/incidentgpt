"""Service-to-service authentication for the JSON API (/api/v1).

The caller is the frontend's server (a backend-for-frontend), never a
browser. It presents a scoped bearer token; it may also say which human
it is acting for, but that claim is carried for audit only -- it is NOT
verified here and must never authorize anything. Verified identity
(checking the human's own signed token) is a separate, later step that
the remediation endpoints will require.
"""
from typing import Annotated

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from incidentgpt.api import service_auth

READ = "r" * 40
APPROVE = "a" * 40


@pytest.fixture(autouse=True)
def tokens(monkeypatch):
    monkeypatch.setenv("INCIDENTGPT_API_TOKENS", f"read:{READ},approve:{APPROVE}")


@pytest.fixture
def client():
    app = FastAPI()

    @app.get("/needs-read")
    def needs_read(
        principal: Annotated[service_auth.Principal, Depends(service_auth.require_scope("read"))],
    ):
        return {"scope": principal.scope, "actor": principal.actor_claim, "verified": principal.actor_verified}

    @app.get("/needs-approve")
    def needs_approve(
        principal: Annotated[service_auth.Principal, Depends(service_auth.require_scope("approve"))],
    ):
        return {"scope": principal.scope}

    return TestClient(app)


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# --- who gets in -------------------------------------------------------


def test_a_request_without_credentials_is_refused(client):
    response = client.get("/needs-read")
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


def test_a_wrong_token_is_refused(client):
    assert client.get("/needs-read", headers=bearer("x" * 40)).status_code == 401


def test_the_read_token_reads(client):
    response = client.get("/needs-read", headers=bearer(READ))
    assert response.status_code == 200
    assert response.json()["scope"] == "read"


def test_the_read_token_cannot_reach_an_approve_endpoint(client):
    assert client.get("/needs-approve", headers=bearer(READ)).status_code == 403


def test_the_approve_token_can_approve(client):
    response = client.get("/needs-approve", headers=bearer(APPROVE))
    assert response.status_code == 200
    assert response.json()["scope"] == "approve"


def test_the_approve_token_can_also_read(client):
    assert client.get("/needs-read", headers=bearer(APPROVE)).status_code == 200


def test_the_scheme_is_case_insensitive(client):
    assert client.get("/needs-read", headers={"Authorization": f"bearer {READ}"}).status_code == 200


@pytest.mark.parametrize("header", ["Basic dXNlcjpwYXNz", f"Token {READ}", READ, "Bearer", "Bearer "])
def test_anything_but_a_bearer_token_is_refused(client, header):
    assert client.get("/needs-read", headers={"Authorization": header}).status_code == 401


def test_the_refusal_does_not_say_why(client):
    # One message for a missing, malformed or wrong credential.
    bodies = {
        client.get("/needs-read").json()["detail"],
        client.get("/needs-read", headers=bearer("x" * 40)).json()["detail"],
        client.get("/needs-read", headers={"Authorization": "Basic abc"}).json()["detail"],
    }
    assert bodies == {"invalid or missing credentials"}


# --- fail closed --------------------------------------------------------


def test_nothing_works_when_no_tokens_are_configured(client, monkeypatch):
    monkeypatch.delenv("INCIDENTGPT_API_TOKENS", raising=False)
    response = client.get("/needs-read", headers=bearer(READ))
    assert response.status_code == 503
    assert "not configured" in response.json()["detail"]


def test_a_blank_configuration_is_not_a_configuration(client, monkeypatch):
    monkeypatch.setenv("INCIDENTGPT_API_TOKENS", "  ")
    assert client.get("/needs-read", headers=bearer(READ)).status_code == 503


def test_a_short_token_is_never_accepted(client, monkeypatch):
    monkeypatch.setenv("INCIDENTGPT_API_TOKENS", "read:short")
    assert client.get("/needs-read", headers=bearer("short")).status_code == 503


def test_an_unknown_scope_is_ignored(client, monkeypatch):
    monkeypatch.setenv("INCIDENTGPT_API_TOKENS", f"admin:{'z' * 40},read:{READ}")
    assert client.get("/needs-read", headers=bearer("z" * 40)).status_code == 401
    assert client.get("/needs-read", headers=bearer(READ)).status_code == 200


def test_a_token_listed_under_two_scopes_is_ambiguous_and_ignored(client, monkeypatch):
    monkeypatch.setenv("INCIDENTGPT_API_TOKENS", f"read:{READ},approve:{READ}")
    assert client.get("/needs-read", headers=bearer(READ)).status_code == 503


def test_one_bad_entry_does_not_disable_the_good_one(client, monkeypatch):
    monkeypatch.setenv("INCIDENTGPT_API_TOKENS", f"read:{READ},approve:tooshort")
    assert client.get("/needs-read", headers=bearer(READ)).status_code == 200
    assert client.get("/needs-approve", headers=bearer("tooshort")).status_code == 401


# --- the acting-user claim ---------------------------------------------


def test_the_actor_claim_is_carried_but_never_verified(client):
    response = client.get(
        "/needs-read", headers={**bearer(READ), "X-IncidentGPT-Actor": "operator@example.com"}
    )
    body = response.json()
    assert body["actor"] == "operator@example.com"
    assert body["verified"] is False


def test_a_missing_actor_claim_is_none(client):
    assert client.get("/needs-read", headers=bearer(READ)).json()["actor"] is None


def test_the_actor_claim_is_cleaned_and_bounded(client):
    response = client.get(
        "/needs-read", headers={**bearer(READ), "X-IncidentGPT-Actor": "  " + "a" * 500 + "  "}
    )
    assert response.json()["actor"] == "a" * 200


def test_an_actor_claim_with_control_characters_is_dropped(client):
    # A header cannot carry CR/LF over HTTP, but a tab or other control
    # character can arrive and must not reach logs or audit records.
    response = client.get("/needs-read", headers={**bearer(READ), "X-IncidentGPT-Actor": "a\tb"})
    assert response.json()["actor"] is None


# --- parsing -------------------------------------------------------------


def test_load_tokens_returns_scope_by_token():
    env = {"INCIDENTGPT_API_TOKENS": f"read:{READ}, approve:{APPROVE}"}
    assert service_auth.load_tokens(env) == {READ: "read", APPROVE: "approve"}


def test_load_tokens_is_empty_for_nothing():
    assert service_auth.load_tokens({}) == {}
