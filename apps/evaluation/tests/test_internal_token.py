"""The evaluation harness authenticates to Core's /internal/* routes (Task 24).

Core now requires a shared bearer token on /internal/incidents/trigger and .../snapshot. The harness uses both
(a negative control opens an investigation through the trigger; every trial freezes a snapshot), so without the
token a whole campaign would be refused trial by trial.
"""
from __future__ import annotations

import types

from evaluation import runner

TOKEN = "internal-token-" + "x" * 30


class _Response:
    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return {"snapshot": "frozen"}


class _Posts:
    def __init__(self, monkeypatch) -> None:
        self.calls: list[dict] = []

        def post(url, json=None, headers=None, timeout=None):
            self.calls.append({"url": url, "headers": headers or {}})
            return _Response()

        monkeypatch.setattr(runner.httpx, "post", post)


def _harness() -> runner.LiveHarness:
    harness = object.__new__(runner.LiveHarness)  # these two calls need no cluster connection
    harness.config = types.SimpleNamespace(core_url="http://core:8000")  # type: ignore[assignment]
    return harness


def test_the_headers_carry_the_token_when_one_is_set():
    assert runner.internal_headers({"INCIDENTGPT_INTERNAL_TOKEN": TOKEN}) == {"Authorization": f"Bearer {TOKEN}"}


def test_the_headers_are_empty_without_a_token():
    assert runner.internal_headers({}) == {}


def test_freezing_a_snapshot_sends_the_token(monkeypatch):
    monkeypatch.setenv("INCIDENTGPT_INTERNAL_TOKEN", TOKEN)
    posts = _Posts(monkeypatch)

    _harness().freeze_snapshot("11111111-1111-1111-1111-111111111111")

    assert posts.calls[0]["url"].endswith("/internal/incidents/11111111-1111-1111-1111-111111111111/snapshot")
    assert posts.calls[0]["headers"] == {"Authorization": f"Bearer {TOKEN}"}


def test_opening_a_negative_control_investigation_sends_the_token(monkeypatch):
    monkeypatch.setenv("INCIDENTGPT_INTERNAL_TOKEN", TOKEN)
    posts = _Posts(monkeypatch)
    harness = _harness()
    harness._pods_for_service = lambda namespace, service: [  # type: ignore[method-assign]
        types.SimpleNamespace(metadata=types.SimpleNamespace(name="payment-abc"))
    ]

    assert harness.open_investigation("demo", "payment") == "payment-abc"

    assert posts.calls[0]["url"].endswith("/internal/incidents/trigger")
    assert posts.calls[0]["headers"] == {"Authorization": f"Bearer {TOKEN}"}
