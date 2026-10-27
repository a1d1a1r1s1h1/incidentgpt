"""The committed API contract (docs/api/openapi.json) matches the code.

The frontend's types are derived from that file, so a change to a
response schema that is not reflected there would silently break the
frontend. Regenerate with `python scripts/export_openapi.py`.
"""
import json
import pathlib

from incidentgpt.api.v1 import openapi

ROOT = pathlib.Path(__file__).resolve().parents[4]
COMMITTED = ROOT / "docs" / "api" / "openapi.json"

EXPECTED_OPERATIONS = {
    "/api/v1/status": "get_status",
    "/api/v1/incidents": "list_incidents",
    "/api/v1/incidents/{incident_id}": "get_incident",
    "/api/v1/incidents/{incident_id}/events": "list_incident_events",
    # One incident's own numbers, read from Prometheus (nothing invented: an unreadable series is named).
    "/api/v1/incidents/{incident_id}/metrics": "get_incident_metrics",
    # Read-only telemetry views over Prometheus (nodes, cluster health, topology, resource usage).
    "/api/v1/infrastructure": "get_infrastructure",
    "/api/v1/metrics/resources": "get_resource_metrics",
}


def test_the_committed_contract_matches_the_code():
    committed = json.loads(COMMITTED.read_text(encoding="utf-8"))
    assert committed == openapi.build_schema(), (
        "docs/api/openapi.json is stale; run `python scripts/export_openapi.py`"
    )


def test_the_contract_is_exactly_the_read_only_v1_routes():
    schema = openapi.build_schema()
    assert set(schema["paths"]) == set(EXPECTED_OPERATIONS)
    for path, operation_id in EXPECTED_OPERATIONS.items():
        assert set(schema["paths"][path]) == {"get"}
        assert schema["paths"][path]["get"]["operationId"] == operation_id


def test_the_contract_declares_bearer_authentication():
    schemes = openapi.build_schema()["components"]["securitySchemes"]
    assert any(s["type"] == "http" and s["scheme"] == "bearer" for s in schemes.values())


def test_nothing_internal_or_browser_facing_is_in_the_contract():
    paths = " ".join(openapi.build_schema()["paths"])
    for private in ("/internal", "/ui", "/login", "/logout", "/health"):
        assert private not in paths


def test_the_contract_never_calls_a_past_incident_resolved():
    # Nothing in the pipeline verifies that an old incident was fixed.
    state = openapi.build_schema()["components"]["schemas"]["IncidentSummary"]["properties"]["state"]
    assert state["enum"] == ["active", "past"]
