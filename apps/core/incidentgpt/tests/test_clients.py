"""Specifies the telemetry query clients' auth behavior.

An in-cluster Prometheus/Loki/Tempo takes no credentials at all -- the
existing, unauthenticated behavior must stay the default. A hosted
store (Grafana Cloud, when this project runs against a cloud cluster
instead of the local kind one) requires HTTP Basic Auth on every
request; these clients must send it when configured to, and the two
modes must not interfere with each other.
"""
from __future__ import annotations

import base64

import httpx

from incidentgpt.context.clients import LokiClient, PrometheusClient, TempoClient


def _capturing_transport(captured: dict, body: dict):
    def handler(request: httpx.Request) -> httpx.Response:
        captured["headers"] = request.headers
        return httpx.Response(200, json=body)

    return httpx.MockTransport(handler)


def test_prometheus_client_sends_no_auth_header_by_default():
    captured: dict = {}
    client = PrometheusClient(
        "http://prometheus:9090",
        transport=_capturing_transport(captured, {"status": "success", "data": {}}),
    )

    client.query("up")

    assert "authorization" not in captured["headers"]


def test_prometheus_client_sends_basic_auth_when_configured():
    captured: dict = {}
    client = PrometheusClient(
        "http://prometheus:9090",
        auth=("instance123", "secret-api-key"),
        transport=_capturing_transport(captured, {"status": "success", "data": {}}),
    )

    client.query("up")

    scheme, _, encoded = captured["headers"]["authorization"].partition(" ")
    assert scheme == "Basic"
    assert base64.b64decode(encoded).decode() == "instance123:secret-api-key"


def test_loki_client_sends_basic_auth_when_configured():
    captured: dict = {}
    client = LokiClient(
        "http://loki:3100",
        auth=("instance456", "another-key"),
        transport=_capturing_transport(captured, {"data": {"result": []}}),
    )

    client.query_range(
        '{namespace="demo"}',
        start=__import__("datetime").datetime(2026, 1, 1),
        end=__import__("datetime").datetime(2026, 1, 2),
    )

    scheme, _, encoded = captured["headers"]["authorization"].partition(" ")
    assert scheme == "Basic"
    assert base64.b64decode(encoded).decode() == "instance456:another-key"


def test_tempo_client_sends_basic_auth_when_configured():
    captured: dict = {}
    client = TempoClient(
        "http://tempo:3200",
        auth=("instance789", "yet-another-key"),
        transport=_capturing_transport(captured, {"traces": []}),
    )

    client.search_trace_ids(
        start=__import__("datetime").datetime(2026, 1, 1),
        end=__import__("datetime").datetime(2026, 1, 2),
    )

    scheme, _, encoded = captured["headers"]["authorization"].partition(" ")
    assert scheme == "Basic"
    assert base64.b64decode(encoded).decode() == "instance789:yet-another-key"
