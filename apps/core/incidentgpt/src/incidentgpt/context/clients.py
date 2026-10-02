"""Thin query clients for the telemetry stores the Context Builder
reads.

Deliberately minimal: each method is one HTTP call returning the
store's raw JSON unmodified. Keeping the payloads verbatim is what
lets an Evidence Snapshot freeze them and a later replay re-parse them
identically -- any normalization here would have to be reproduced at
replay time.
"""
from __future__ import annotations

import datetime
from typing import Any

import httpx

_TIMEOUT_SECONDS = 15.0


class PrometheusClient:
    def __init__(
        self,
        base_url: str,
        *,
        auth: tuple[str, str] | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        # auth is None (no credentials sent) for the in-cluster store
        # this project runs against locally; a hosted store (Grafana
        # Cloud, for the optional cloud-hosted path) requires HTTP
        # Basic Auth on every request, which httpx.Client applies
        # natively given a (username, password) tuple. transport exists
        # only so tests can intercept requests without a real network.
        self.base_url = base_url.rstrip("/")
        self._auth = auth
        self._transport = transport

    def query(self, query: str) -> dict[str, Any]:
        """Instant query -- the value now, not a series.

        The triage view asks what is true at this moment, and a range
        query answers a different question at several times the cost.
        """
        with httpx.Client(timeout=_TIMEOUT_SECONDS, auth=self._auth, transport=self._transport) as client:
            response = client.get(f"{self.base_url}/api/v1/query", params={"query": query})
            response.raise_for_status()
            return response.json()

    def query_range(
        self,
        query: str,
        start: datetime.datetime,
        end: datetime.datetime,
        step: str = "15s",
    ) -> dict[str, Any]:
        with httpx.Client(timeout=_TIMEOUT_SECONDS, auth=self._auth, transport=self._transport) as client:
            response = client.get(
                f"{self.base_url}/api/v1/query_range",
                params={
                    "query": query,
                    "start": start.timestamp(),
                    "end": end.timestamp(),
                    "step": step,
                },
            )
            response.raise_for_status()
            return response.json()


class LokiClient:
    def __init__(
        self,
        base_url: str,
        *,
        auth: tuple[str, str] | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._auth = auth
        self._transport = transport

    def query_range(
        self,
        logql: str,
        start: datetime.datetime,
        end: datetime.datetime,
        limit: int = 1000,
    ) -> dict[str, Any]:
        with httpx.Client(timeout=_TIMEOUT_SECONDS, auth=self._auth, transport=self._transport) as client:
            response = client.get(
                f"{self.base_url}/loki/api/v1/query_range",
                params={
                    "query": logql,
                    # Loki takes nanosecond timestamps, unlike Prometheus.
                    "start": int(start.timestamp() * 1e9),
                    "end": int(end.timestamp() * 1e9),
                    "limit": limit,
                    "direction": "forward",
                },
            )
            response.raise_for_status()
            return response.json()


class TempoClient:
    def __init__(
        self,
        base_url: str,
        *,
        auth: tuple[str, str] | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._auth = auth
        self._transport = transport

    def search_trace_ids(
        self, start: datetime.datetime, end: datetime.datetime, limit: int = 20
    ) -> list[str]:
        with httpx.Client(timeout=_TIMEOUT_SECONDS, auth=self._auth, transport=self._transport) as client:
            response = client.get(
                f"{self.base_url}/api/search",
                params={
                    "start": int(start.timestamp()),
                    "end": int(end.timestamp()),
                    "limit": limit,
                },
            )
            response.raise_for_status()
            return [trace["traceID"] for trace in response.json().get("traces", [])]

    def get_trace(self, trace_id: str) -> dict[str, Any]:
        with httpx.Client(timeout=_TIMEOUT_SECONDS, auth=self._auth, transport=self._transport) as client:
            response = client.get(f"{self.base_url}/api/traces/{trace_id}")
            response.raise_for_status()
            return response.json()
