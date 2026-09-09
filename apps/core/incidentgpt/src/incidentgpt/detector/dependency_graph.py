"""Application Dependency Graph: derive service-to-service call edges
from Tempo trace data. `extract_edges_from_trace` is a pure function
over one trace's JSON (Tempo's /api/traces/<id> response, OTLP JSON
shape); `query_dependency_graph` is the thin layer that queries
Tempo's search API for a time window and aggregates edges across all
matching traces.
"""
from __future__ import annotations

import datetime
from typing import Any

import httpx


def _service_name(resource: dict[str, Any]) -> str | None:
    for attr in resource.get("attributes", []):
        if attr.get("key") == "service.name":
            return attr.get("value", {}).get("stringValue")
    return None


def extract_edges_from_trace(trace: dict[str, Any]) -> set[tuple[str, str]]:
    span_id_to_service: dict[str, str] = {}
    span_id_to_parent: dict[str, str | None] = {}

    for batch in trace.get("batches", []):
        service_name = _service_name(batch.get("resource", {}))
        for scope_span in batch.get("scopeSpans", []):
            for span in scope_span.get("spans", []):
                span_id = span.get("spanId")
                if span_id is None or service_name is None:
                    continue
                span_id_to_service[span_id] = service_name
                span_id_to_parent[span_id] = span.get("parentSpanId") or None

    edges: set[tuple[str, str]] = set()
    for span_id, parent_id in span_id_to_parent.items():
        if not parent_id:
            continue
        callee_service = span_id_to_service.get(span_id)
        caller_service = span_id_to_service.get(parent_id)
        if caller_service and callee_service and caller_service != callee_service:
            edges.add((caller_service, callee_service))
    return edges


def query_dependency_graph(
    tempo_base_url: str, start: datetime.datetime, end: datetime.datetime
) -> set[tuple[str, str]]:
    with httpx.Client(timeout=10.0) as client:
        resp = client.get(
            f"{tempo_base_url}/api/search",
            params={"start": int(start.timestamp()), "end": int(end.timestamp())},
        )
        resp.raise_for_status()
        trace_ids = [t["traceID"] for t in resp.json().get("traces", [])]

        edges: set[tuple[str, str]] = set()
        for trace_id in trace_ids:
            trace_resp = client.get(f"{tempo_base_url}/api/traces/{trace_id}")
            trace_resp.raise_for_status()
            edges |= extract_edges_from_trace(trace_resp.json())
        return edges
