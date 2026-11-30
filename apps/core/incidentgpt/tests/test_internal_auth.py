"""/internal/* needs a token, and fails closed without one.

Core's /internal/incidents/trigger opens incidents (and so starts AI calls) and /internal/incidents/{id}/snapshot
freezes evidence; they were left open to the session gate because the Watcher, Alertmanager and the evaluation
harness cannot sign in to a browser. Open to the gate meant open to anything that could reach the port, so the
security review (Task 24) found them unauthenticated: anyone with network reach could create incidents.

They now take a shared bearer token (`INCIDENTGPT_INTERNAL_TOKEN`, from a Kubernetes Secret). With no token
configured, or one that is too short to be a secret, the routes answer 503 instead of letting everyone in; the
token travels in the Authorization header only, never in the URL.
"""
from __future__ import annotations

import importlib
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from incidentgpt.detector import service


def _import_app():
    """Import Core's app without needing a cluster.

    `incidentgpt.api.app` loads a kubeconfig the moment it is imported (in-cluster, else ~/.kube/config), so it
    imports on a developer's machine but not on CI, which has neither. These tests never talk to Kubernetes, so the
    in-cluster loader is stubbed for the import only.
    """
    with patch("kubernetes.config.load_incluster_config"):
        return importlib.import_module("incidentgpt.api.app")


app_module = _import_app()
app = app_module.app

TOKEN = "internal-token-" + "x" * 30  # 45 characters
PAYLOAD = {
    "source": "watcher",
    "namespace": "demo",
    "workload": "payment-abc",
    "failure_family": "memory_exhaustion",
    "reason": "OOMKilled",
    "detected_at": "2026-11-12T22:01:44+00:00",
    "raw": {},
}


class _Connection:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@pytest.fixture
def reached(monkeypatch):
    """Records whether a request got past the authentication into the route itself."""
    calls: list[str] = []
    monkeypatch.setattr(app_module.db, "get_connection", lambda: _Connection())
    monkeypatch.setattr(service, "handle_trigger", lambda conn, trigger: (calls.append("handled"), ("incident-1", False))[1])
    return calls


@pytest.fixture
def client():
    return TestClient(app, follow_redirects=False)


def _post_trigger(client, token=None, **kwargs):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return client.post("/internal/incidents/trigger", json=PAYLOAD, headers=headers, **kwargs)


def test_with_no_token_configured_the_routes_refuse_everyone(client, reached, monkeypatch):
    monkeypatch.delenv("INCIDENTGPT_INTERNAL_TOKEN", raising=False)

    response = _post_trigger(client, token=TOKEN)

    assert response.status_code == 503
    assert reached == []


def test_a_token_too_short_to_be_a_secret_counts_as_not_configured(client, reached, monkeypatch):
    monkeypatch.setenv("INCIDENTGPT_INTERNAL_TOKEN", "short")

    response = _post_trigger(client, token="short")

    assert response.status_code == 503
    assert reached == []


def test_a_request_with_no_token_is_refused(client, reached, monkeypatch):
    monkeypatch.setenv("INCIDENTGPT_INTERNAL_TOKEN", TOKEN)

    response = _post_trigger(client)

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert reached == []


def test_a_wrong_token_is_refused(client, reached, monkeypatch):
    monkeypatch.setenv("INCIDENTGPT_INTERNAL_TOKEN", TOKEN)

    response = _post_trigger(client, token=TOKEN[:-1] + "y")

    assert response.status_code == 401
    assert reached == []


def test_the_token_is_not_accepted_in_the_url(client, reached, monkeypatch):
    # A URL ends up in logs and proxies; only the Authorization header carries the secret.
    monkeypatch.setenv("INCIDENTGPT_INTERNAL_TOKEN", TOKEN)

    response = client.post(f"/internal/incidents/trigger?token={TOKEN}", json=PAYLOAD)

    assert response.status_code == 401
    assert reached == []


def test_the_right_token_reaches_the_route(client, reached, monkeypatch):
    monkeypatch.setenv("INCIDENTGPT_INTERNAL_TOKEN", TOKEN)

    response = _post_trigger(client, token=TOKEN)

    assert response.status_code == 200
    assert response.json() == {"results": [{"incident_id": "incident-1", "created": False}]}
    assert reached == ["handled"]


def test_the_snapshot_route_needs_the_token_too(client, reached, monkeypatch):
    monkeypatch.setenv("INCIDENTGPT_INTERNAL_TOKEN", TOKEN)

    response = client.post("/internal/incidents/11111111-1111-1111-1111-111111111111/snapshot")

    assert response.status_code == 401  # refused before it looks the incident up
    assert reached == []


def test_the_health_probe_stays_open(client, monkeypatch):
    monkeypatch.setenv("INCIDENTGPT_INTERNAL_TOKEN", TOKEN)

    assert client.get("/health").status_code == 200
