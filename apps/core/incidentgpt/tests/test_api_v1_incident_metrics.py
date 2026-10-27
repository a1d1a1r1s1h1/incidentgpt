"""GET /api/v1/incidents/{id}/metrics: the incident's own numbers, read from Prometheus.

The incident page's Metrics panel was empty because nothing served a series for ONE incident. This does,
from the queries Core already stored with the incident (memory, CPU and CPU throttling of its pods) plus two
read from kube-state-metrics for its deployment (replicas unavailable, container restarts). Same rule as
/infrastructure: **nothing is invented**. A query that fails, returns nothing or returns only non-numbers is
named in `unavailable` and left out; it is never a zero or a plausible value, and one broken query does not
blank the others.

Names that come from the incident (namespace, deployment, pods) are put into the derived queries, so they
are checked first: anything that is not a plain Kubernetes name never reaches a query.
"""

from __future__ import annotations

import datetime
import uuid
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
from incidentgpt.api.v1 import incident_metrics
from incidentgpt.api.v1 import router as v1
from test_api_v1_infrastructure import FakeProm, matrix

TOKEN = "t" * 48
AUTH = {"Authorization": f"Bearer {TOKEN}"}
NOW = datetime.datetime(2026, 10, 27, 18, 0, 0, tzinfo=datetime.UTC)
DETECTED = NOW - datetime.timedelta(minutes=20)
WINDOW_START = DETECTED - datetime.timedelta(minutes=10)
WINDOW_END = DETECTED + datetime.timedelta(minutes=2)
INCIDENT_ID = uuid.UUID("0f6b1c3e-5a52-4d0e-9a55-2f6f1d2b7a10")

Q_MEMORY = "memory-ratio-query"
Q_CPU = "cpu-usage-ratio-query"
Q_THROTTLED = "cpu-throttled-query"
Q_UNAVAILABLE = incident_metrics.Q_REPLICAS_UNAVAILABLE.format(ns="demo", deployment="payment")
Q_RESTARTS = incident_metrics.Q_RESTARTS.format(ns="demo", pods="payment-abc|payment-def")

T0 = (NOW - datetime.timedelta(minutes=19)).timestamp()
T1 = T0 + 15
T2 = T0 + 30


def incident(**changes: Any) -> dict[str, Any]:
    record: dict[str, Any] = {
        "incident_id": str(INCIDENT_ID),
        "detected_at": DETECTED,
        "scope": {"namespace": "demo", "deployment": "payment", "pod": "payment-abc"},
        "evidence_pointers": {
            "pods": ["payment-abc", "payment-def"],
            "prometheus_queries": {
                "memory_ratio": Q_MEMORY,
                "cpu_usage_ratio": Q_CPU,
                "cpu_throttled_pct": Q_THROTTLED,
            },
            "window": {"start": WINDOW_START.isoformat(), "end": WINDOW_END.isoformat()},
        },
    }
    record.update(changes)
    return record


class RecordingProm(FakeProm):
    def __init__(self, ranges=None, failing=()):
        super().__init__(ranges=ranges, failing=failing)
        self.calls: list[tuple[str, datetime.datetime, datetime.datetime, str]] = []

    def query_range(self, query, start, end, step="15s"):
        self.calls.append((query, start, end, step))
        return super().query_range(query, start, end, step)


def healthy() -> dict[str, Any]:
    return {
        Q_MEMORY: matrix(
            [
                ({"pod": "payment-abc"}, [(T0, 0.5), (T1, 0.9)]),
                ({"pod": "payment-def"}, [(T0, 0.6), (T1, 0.7)]),
            ]
        ),
        Q_CPU: matrix([({"pod": "payment-abc"}, [(T0, 0.1), (T1, 0.2)])]),
        Q_THROTTLED: matrix([({"pod": "payment-abc"}, [(T0, 0.0), (T1, 0.25)])]),
        Q_UNAVAILABLE: matrix([({}, [(T0, 0), (T1, 1)])]),
        Q_RESTARTS: matrix([({}, [(T0, 0), (T1, 2)])]),
    }


def by_name(result):
    return {series.name: series for series in result.series}


# ------------------------------------------------------------------------------------ the series


def test_returns_each_readable_series_with_the_highest_pod_as_a_percent():
    result = incident_metrics.build_incident_metrics(RecordingProm(ranges=healthy()), incident(), now=NOW)
    series = by_name(result)
    assert [s.name for s in result.series] == [
        "memory_ratio",
        "cpu_usage_ratio",
        "cpu_throttled_pct",
        "replicas_unavailable",
        "container_restarts",
    ]
    # Two pods at each time: the series is the highest of them, as a percent of the limit, to one decimal.
    assert [p.value for p in series["memory_ratio"].points] == [60.0, 90.0]
    assert series["memory_ratio"].unit == "%"
    assert "highest pod" in series["memory_ratio"].label
    assert [p.value for p in series["cpu_throttled_pct"].points] == [0.0, 25.0]
    assert [p.value for p in series["replicas_unavailable"].points] == [0.0, 1.0]
    assert series["replicas_unavailable"].unit == "replicas"
    assert [p.value for p in series["container_restarts"].points] == [0.0, 2.0]
    assert result.unavailable == []
    assert series["memory_ratio"].points[0].t == datetime.datetime.fromtimestamp(T0, datetime.UTC)


def test_a_memory_ratio_over_the_limit_is_shown_as_it_is_not_capped():
    prom = RecordingProm(ranges={**healthy(), Q_MEMORY: matrix([({"pod": "payment-abc"}, [(T0, 1.3)])])})
    result = incident_metrics.build_incident_metrics(prom, incident(), now=NOW)
    assert by_name(result)["memory_ratio"].points[0].value == 130.0


# --------------------------------------------------------------------- nothing is invented


def test_a_failed_query_is_named_unavailable_and_the_rest_carry_on():
    prom = RecordingProm(ranges=healthy(), failing={Q_CPU})
    result = incident_metrics.build_incident_metrics(prom, incident(), now=NOW)
    assert result.unavailable == ["cpu_usage_ratio"]
    assert "cpu_usage_ratio" not in by_name(result)
    assert "memory_ratio" in by_name(result)


def test_a_query_with_no_data_is_unavailable_not_a_flat_zero():
    ranges = healthy()
    del ranges[Q_MEMORY]  # the fake answers an empty result for an unknown query
    result = incident_metrics.build_incident_metrics(RecordingProm(ranges=ranges), incident(), now=NOW)
    assert "memory_ratio" in result.unavailable
    assert "memory_ratio" not in by_name(result)


def test_a_non_numeric_point_is_dropped_never_zeroed_and_all_dropped_is_unavailable():
    ranges = {
        **healthy(),
        Q_CPU: matrix([({"pod": "payment-abc"}, [(T0, "NaN"), (T1, 0.2), (T2, "+Inf")])]),
        Q_THROTTLED: matrix([({"pod": "payment-abc"}, [(T0, "NaN")])]),
    }
    result = incident_metrics.build_incident_metrics(RecordingProm(ranges=ranges), incident(), now=NOW)
    assert [p.value for p in by_name(result)["cpu_usage_ratio"].points] == [20.0]
    assert "cpu_throttled_pct" in result.unavailable


def test_prometheus_being_down_is_a_normal_answer_with_everything_unavailable():
    prom = RecordingProm(ranges=healthy(), failing={Q_MEMORY, Q_CPU, Q_THROTTLED, Q_UNAVAILABLE, Q_RESTARTS})
    result = incident_metrics.build_incident_metrics(prom, incident(), now=NOW)
    assert result.series == []
    assert sorted(result.unavailable) == sorted(
        ["memory_ratio", "cpu_usage_ratio", "cpu_throttled_pct", "replicas_unavailable", "container_restarts"]
    )


def test_an_incident_whose_queries_were_never_stored_still_gets_what_its_scope_allows():
    record = incident(evidence_pointers=None)
    result = incident_metrics.build_incident_metrics(RecordingProm(ranges=healthy()), record, now=NOW)
    # The three stored queries are not there to run; the deployment's own can be asked from its scope.
    assert set(result.unavailable) >= {"memory_ratio", "cpu_usage_ratio", "cpu_throttled_pct"}
    assert "replicas_unavailable" in by_name(result)
    # No pods recorded, so the restart query cannot be built honestly.
    assert "container_restarts" in result.unavailable


# --------------------------------------------------------------------- names and the window


def test_names_that_are_not_plain_kubernetes_names_never_reach_a_query():
    hostile = 'payment"} or vector(1) #'
    record = incident(
        scope={"namespace": "demo", "deployment": hostile},
        evidence_pointers={
            "pods": ['x"} or vector(1) #'],
            "prometheus_queries": {},
            "window": {"start": WINDOW_START.isoformat(), "end": WINDOW_END.isoformat()},
        },
    )
    prom = RecordingProm(ranges=healthy())
    result = incident_metrics.build_incident_metrics(prom, record, now=NOW)
    assert all("vector(1)" not in call[0] for call in prom.calls)
    assert {"replicas_unavailable", "container_restarts"} <= set(result.unavailable)


def test_the_window_starts_before_the_evidence_and_ends_shortly_after_it():
    prom = RecordingProm(ranges=healthy())
    result = incident_metrics.build_incident_metrics(prom, incident(), now=NOW)
    _, start, end, step = prom.calls[0]
    assert start == WINDOW_START - datetime.timedelta(minutes=5)
    assert end == min(NOW, WINDOW_END + datetime.timedelta(minutes=15))
    assert result.window_start == start and result.window_end == end
    # Bounded: never more than ~120 points however long the window is.
    span = (end - start).total_seconds()
    assert span / int(step.rstrip("s")) <= 121
    assert result.step_seconds == int(step.rstrip("s"))


def test_a_live_incident_is_read_up_to_now():
    fresh = incident(detected_at=NOW - datetime.timedelta(minutes=1))
    fresh["evidence_pointers"]["window"] = {
        "start": (NOW - datetime.timedelta(minutes=11)).isoformat(),
        "end": NOW.isoformat(),
    }
    prom = RecordingProm(ranges=healthy())
    incident_metrics.build_incident_metrics(prom, fresh, now=NOW)
    assert prom.calls[0][2] == NOW


def test_a_missing_window_falls_back_to_the_detection_time():
    record = incident()
    del record["evidence_pointers"]["window"]
    prom = RecordingProm(ranges=healthy())
    incident_metrics.build_incident_metrics(prom, record, now=NOW)
    assert prom.calls[0][1] == DETECTED - datetime.timedelta(minutes=15)


# ------------------------------------------------------------------------------------- the route


def client_for(prom, monkeypatch, record: dict[str, Any] | None) -> TestClient:
    monkeypatch.setenv("INCIDENTGPT_API_TOKENS", f"read:{TOKEN}")
    monkeypatch.setattr(v1, "_now", lambda: NOW)
    monkeypatch.setattr(v1.repository, "get_incident", lambda conn, incident_id: record)
    app = FastAPI()
    app.include_router(v1.router)
    app.dependency_overrides[v1.prometheus_client] = lambda: prom
    app.dependency_overrides[v1.db_conn] = lambda: object()
    return TestClient(app)


def test_the_route_serves_the_incidents_series(monkeypatch):
    client = client_for(RecordingProm(ranges=healthy()), monkeypatch, incident())
    response = client.get(f"/api/v1/incidents/{INCIDENT_ID}/metrics", headers=AUTH)
    assert response.status_code == 200
    body = response.json()
    assert [s["name"] for s in body["series"]][:2] == ["memory_ratio", "cpu_usage_ratio"]
    assert body["unavailable"] == []
    assert body["step_seconds"] > 0


def test_the_route_says_not_found_for_an_unknown_incident(monkeypatch):
    client = client_for(RecordingProm(), monkeypatch, None)
    assert client.get(f"/api/v1/incidents/{INCIDENT_ID}/metrics", headers=AUTH).status_code == 404


def test_the_route_needs_the_token_like_every_other(monkeypatch):
    client = client_for(RecordingProm(ranges=healthy()), monkeypatch, incident())
    assert client.get(f"/api/v1/incidents/{INCIDENT_ID}/metrics").status_code in (401, 403)


def test_the_route_answers_200_with_everything_unavailable_when_prometheus_is_down(monkeypatch):
    prom = RecordingProm(ranges=healthy(), failing={Q_MEMORY, Q_CPU, Q_THROTTLED, Q_UNAVAILABLE, Q_RESTARTS})
    client = client_for(prom, monkeypatch, incident())
    response = client.get(f"/api/v1/incidents/{INCIDENT_ID}/metrics", headers=AUTH)
    assert response.status_code == 200
    assert response.json()["series"] == []
    assert len(response.json()["unavailable"]) == 5
