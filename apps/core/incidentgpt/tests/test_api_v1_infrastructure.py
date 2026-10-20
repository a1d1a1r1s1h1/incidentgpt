"""GET /api/v1/infrastructure and GET /api/v1/metrics/resources.

Read-only views over Prometheus (node-exporter and kube-state-metrics): real node CPU and
memory, network, cluster-wide Kubernetes health, and a topology of nodes and the application's
workloads. The rules that matter, each tested:

* nothing is invented: a failed or malformed query makes THAT part null (and names it in
  `unavailable`), never a zero, a default, or a plausible number;
* parts fail independently, so one broken query does not blank the rest;
* the topology's edges come only from where pods really run;
* restarting pods are not counted twice.

The Prometheus payloads below are shaped like the real ones from this project's kind cluster.
"""

from __future__ import annotations

import datetime
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from incidentgpt.api.v1 import infrastructure as infra
from incidentgpt.api.v1 import router as v1

TOKEN = "t" * 48
AUTH = {"Authorization": f"Bearer {TOKEN}"}
NOW = datetime.datetime(2026, 10, 15, 20, 0, 0, tzinfo=datetime.UTC)
NS = "demo"


def vector(series: list[tuple[dict[str, str], float | str]]) -> dict[str, Any]:
    return {
        "status": "success",
        "data": {
            "resultType": "vector",
            "result": [{"metric": labels, "value": [1760558400.0, str(value)]} for labels, value in series],
        },
    }


def matrix(series: list[tuple[dict[str, str], list[tuple[float, float | str]]]]) -> dict[str, Any]:
    return {
        "status": "success",
        "data": {
            "resultType": "matrix",
            "result": [
                {"metric": labels, "values": [[ts, str(value)] for ts, value in values]}
                for labels, values in series
            ],
        },
    }


class FakeProm:
    """Answers exact queries from a table; anything not in the table is an empty result."""

    def __init__(self, instant=None, ranges=None, failing=()):
        self.instant = instant or {}
        self.ranges = ranges or {}
        self.failing = set(failing)
        self.queries: list[str] = []

    def query(self, query: str) -> dict[str, Any]:
        self.queries.append(query)
        if query in self.failing:
            raise httpx.ConnectError("prometheus is down")
        return self.instant.get(query, vector([]))

    def query_range(self, query, start, end, step="15s"):
        self.queries.append(query)
        if query in self.failing:
            raise httpx.ConnectError("prometheus is down")
        return self.ranges.get(query, matrix([]))


def make_client(prom: FakeProm, monkeypatch, cluster: str | None = "incidentgpt") -> TestClient:
    monkeypatch.setenv("INCIDENTGPT_API_TOKENS", f"read:{TOKEN}")
    if cluster is None:
        monkeypatch.delenv("CLUSTER_NAME", raising=False)
    else:
        monkeypatch.setenv("CLUSTER_NAME", cluster)
    monkeypatch.setattr(v1, "_now", lambda: NOW)
    app = FastAPI()
    app.include_router(v1.router)
    app.dependency_overrides[v1.prometheus_client] = lambda: prom
    return TestClient(app)


# ----------------------------------------------------------------------------- infrastructure

NODES = ["incidentgpt-control-plane", "incidentgpt-worker", "incidentgpt-worker2"]


def ready_vector(ready: dict[str, bool]) -> dict[str, Any]:
    return vector([({"node": n, "condition": "Ready", "status": "true"}, 1 if ok else 0) for n, ok in ready.items()])


def pods_by_phase(running=0, pending=0, failed=0, unknown=0) -> dict[str, Any]:
    rows = [({"phase": "Running"}, running), ({"phase": "Pending"}, pending), ({"phase": "Failed"}, failed), ({"phase": "Unknown"}, unknown)]
    return vector([(labels, value) for labels, value in rows if value])


def healthy_cluster(**overrides) -> FakeProm:
    instant = {
        infra.Q_NODE_READY: ready_vector({n: True for n in NODES}),
        infra.Q_NODE_PRESSURE: vector([]),
        infra.Q_PODS_BY_PHASE: pods_by_phase(running=38),
        infra.Q_PODS_RESTARTING: vector([]),  # an empty count means none are restarting
        infra.Q_DEPLOYMENTS_TOTAL: vector([({}, 15)]),
        infra.Q_DEPLOYMENTS_AVAILABLE: vector([({}, 15)]),
        infra.Q_DEPLOY_SPEC.format(ns=NS): vector([({"deployment": "checkout"}, 1), ({"deployment": "payment"}, 1)]),
        infra.Q_DEPLOY_AVAILABLE.format(ns=NS): vector([({"deployment": "checkout"}, 1), ({"deployment": "payment"}, 1)]),
        infra.Q_POD_PLACEMENT.format(ns=NS): vector(
            [
                ({"pod": "checkout-5ddd-aaaaa", "node": "incidentgpt-worker", "created_by_kind": "ReplicaSet", "created_by_name": "checkout-5ddd"}, 1),
                ({"pod": "payment-857c-bbbbb", "node": "incidentgpt-worker2", "created_by_kind": "ReplicaSet", "created_by_name": "payment-857c"}, 1),
            ]
        ),
        infra.Q_REPLICASET_OWNER.format(ns=NS): vector(
            [
                ({"replicaset": "checkout-5ddd", "owner_name": "checkout", "owner_kind": "Deployment"}, 1),
                ({"replicaset": "payment-857c", "owner_name": "payment", "owner_kind": "Deployment"}, 1),
            ]
        ),
    }
    instant.update(overrides)
    return FakeProm(instant=instant)


def get_infra(prom: FakeProm, monkeypatch, **kwargs) -> dict[str, Any]:
    response = make_client(prom, monkeypatch, **kwargs).get("/api/v1/infrastructure", headers=AUTH)
    assert response.status_code == 200, response.text
    return response.json()


class TestInfrastructure:
    def test_a_healthy_cluster(self, monkeypatch):
        body = get_infra(healthy_cluster(), monkeypatch)
        assert body["unavailable"] == []
        assert body["cluster_name"] == "incidentgpt"
        assert body["namespace"] == NS
        assert [n["name"] for n in body["nodes"]] == NODES
        assert all(n["ready"] and n["pressure"] == [] for n in body["nodes"])
        assert body["kube"] == {
            "pods": {"running": 38, "pending": 0, "failed": 0, "restarting": 0},
            "nodes": {"ready": 3, "not_ready": 0},
            "deployments": {"available": 15, "degraded": 0},
        }

    def test_restarting_pods_are_not_counted_twice(self, monkeypatch):
        prom = healthy_cluster(
            **{
                infra.Q_PODS_BY_PHASE: pods_by_phase(running=10),
                infra.Q_PODS_RESTARTING: vector([({}, 3)]),
            }
        )
        pods = get_infra(prom, monkeypatch)["kube"]["pods"]
        assert pods == {"running": 7, "pending": 0, "failed": 0, "restarting": 3}

    def test_failed_and_unknown_pods_are_both_failed_and_pending_is_pending(self, monkeypatch):
        prom = healthy_cluster(**{infra.Q_PODS_BY_PHASE: pods_by_phase(running=5, pending=2, failed=1, unknown=1)})
        assert get_infra(prom, monkeypatch)["kube"]["pods"] == {"running": 5, "pending": 2, "failed": 2, "restarting": 0}

    def test_degraded_deployments_are_the_ones_below_their_desired_replicas(self, monkeypatch):
        prom = healthy_cluster(**{infra.Q_DEPLOYMENTS_TOTAL: vector([({}, 15)]), infra.Q_DEPLOYMENTS_AVAILABLE: vector([({}, 12)])})
        assert get_infra(prom, monkeypatch)["kube"]["deployments"] == {"available": 12, "degraded": 3}

    def test_a_node_that_is_not_ready_is_reported_so_and_counted(self, monkeypatch):
        prom = healthy_cluster(**{infra.Q_NODE_READY: ready_vector({**{n: True for n in NODES}, "incidentgpt-worker": False})})
        body = get_infra(prom, monkeypatch)
        assert {n["name"]: n["ready"] for n in body["nodes"]}["incidentgpt-worker"] is False
        assert body["kube"]["nodes"] == {"ready": 2, "not_ready": 1}

    def test_node_pressure_is_reported_by_name(self, monkeypatch):
        prom = healthy_cluster(
            **{infra.Q_NODE_PRESSURE: vector([({"node": "incidentgpt-worker2", "condition": "MemoryPressure"}, 1), ({"node": "incidentgpt-worker2", "condition": "DiskPressure"}, 1)])}
        )
        nodes = {n["name"]: n for n in get_infra(prom, monkeypatch)["nodes"]}
        assert nodes["incidentgpt-worker2"]["pressure"] == ["DiskPressure", "MemoryPressure"]
        assert nodes["incidentgpt-worker"]["pressure"] == []

    def test_the_cluster_name_comes_from_configuration_or_is_null(self, monkeypatch):
        assert get_infra(healthy_cluster(), monkeypatch, cluster="demo-cluster")["cluster_name"] == "demo-cluster"
        assert get_infra(healthy_cluster(), monkeypatch, cluster=None)["cluster_name"] is None


class TestTopology:
    def topology(self, prom, monkeypatch):
        body = get_infra(prom, monkeypatch)
        topology = body["topology"]
        return {n["id"]: n for n in topology["nodes"]}, {(e["source"], e["target"]) for e in topology["edges"]}

    def test_nodes_and_the_application_workloads_with_edges_from_where_pods_really_run(self, monkeypatch):
        nodes, edges = self.topology(healthy_cluster(), monkeypatch)
        assert {i for i, n in nodes.items() if n["kind"] == "node"} == {f"node:{n}" for n in NODES}
        assert {i for i, n in nodes.items() if n["kind"] == "workload"} == {"workload:checkout", "workload:payment"}
        assert edges == {
            ("node:incidentgpt-worker", "workload:checkout"),
            ("node:incidentgpt-worker2", "workload:payment"),
        }

    def test_a_workload_on_two_nodes_has_one_edge_to_each_and_never_duplicates(self, monkeypatch):
        placement = vector(
            [
                ({"pod": "a1", "node": "incidentgpt-worker", "created_by_name": "checkout-5ddd"}, 1),
                ({"pod": "a2", "node": "incidentgpt-worker", "created_by_name": "checkout-5ddd"}, 1),
                ({"pod": "a3", "node": "incidentgpt-worker2", "created_by_name": "checkout-5ddd"}, 1),
            ]
        )
        _, edges = self.topology(healthy_cluster(**{infra.Q_POD_PLACEMENT.format(ns=NS): placement}), monkeypatch)
        assert edges == {("node:incidentgpt-worker", "workload:checkout"), ("node:incidentgpt-worker2", "workload:checkout")}

    def test_pods_with_no_node_or_no_deployment_owner_add_no_edge(self, monkeypatch):
        placement = vector(
            [
                ({"pod": "pending-pod", "node": "", "created_by_name": "checkout-5ddd"}, 1),
                ({"pod": "bare-pod", "node": "incidentgpt-worker", "created_by_name": ""}, 1),
                ({"pod": "orphan", "node": "incidentgpt-worker", "created_by_name": "unknown-rs"}, 1),
            ]
        )
        _, edges = self.topology(healthy_cluster(**{infra.Q_POD_PLACEMENT.format(ns=NS): placement}), monkeypatch)
        assert edges == set()

    def test_statuses_come_from_real_readiness_and_replicas(self, monkeypatch):
        prom = healthy_cluster(
            **{
                infra.Q_NODE_READY: ready_vector({"incidentgpt-control-plane": True, "incidentgpt-worker": False, "incidentgpt-worker2": True}),
                infra.Q_NODE_PRESSURE: vector([({"node": "incidentgpt-worker2", "condition": "MemoryPressure"}, 1)]),
                infra.Q_DEPLOY_SPEC.format(ns=NS): vector([({"deployment": "checkout"}, 2), ({"deployment": "payment"}, 1), ({"deployment": "cart"}, 1), ({"deployment": "idle"}, 0)]),
                infra.Q_DEPLOY_AVAILABLE.format(ns=NS): vector([({"deployment": "checkout"}, 1), ({"deployment": "payment"}, 1), ({"deployment": "cart"}, 0), ({"deployment": "idle"}, 0)]),
            }
        )
        nodes, _ = self.topology(prom, monkeypatch)
        assert nodes["node:incidentgpt-control-plane"]["status"] == "healthy"
        assert nodes["node:incidentgpt-worker"]["status"] == "critical"  # not ready
        assert nodes["node:incidentgpt-worker2"]["status"] == "degraded"  # under pressure
        assert nodes["workload:payment"]["status"] == "healthy"  # 1 of 1
        assert nodes["workload:checkout"]["status"] == "degraded"  # 1 of 2
        assert nodes["workload:cart"]["status"] == "critical"  # 0 of 1
        assert nodes["workload:idle"]["status"] == "unknown"  # scaled to zero: not "healthy"

    def test_it_only_asks_about_the_application_namespace(self, monkeypatch):
        prom = healthy_cluster()
        get_infra(prom, monkeypatch)
        topology_queries = [q for q in prom.queries if "namespace=" in q]
        assert topology_queries and all(f'namespace="{NS}"' in q for q in topology_queries)


class TestInfrastructureNeverInventsData:
    def test_one_failed_query_nulls_only_its_own_part(self, monkeypatch):
        prom = healthy_cluster()
        prom.failing.add(infra.Q_PODS_BY_PHASE)
        body = get_infra(prom, monkeypatch)
        assert body["kube"] is None
        assert "kube" in body["unavailable"]
        assert body["nodes"] is not None and body["topology"] is not None  # untouched
        assert "nodes" not in body["unavailable"] and "topology" not in body["unavailable"]

    def test_the_topology_needs_all_of_its_inputs_or_it_is_null(self, monkeypatch):
        prom = healthy_cluster()
        prom.failing.add(infra.Q_REPLICASET_OWNER.format(ns=NS))
        body = get_infra(prom, monkeypatch)
        assert body["topology"] is None and "topology" in body["unavailable"]
        assert body["kube"] is not None

    def test_prometheus_being_down_is_a_200_with_everything_null_and_named(self, monkeypatch):
        prom = healthy_cluster()
        prom.failing = set(prom.instant)
        body = get_infra(prom, monkeypatch)
        assert body["nodes"] is None and body["kube"] is None and body["topology"] is None
        assert sorted(body["unavailable"]) == ["kube", "nodes", "topology"]

    def test_no_nodes_reported_is_unavailable_not_zero_nodes(self, monkeypatch):
        # "0 of 0 nodes ready" is a cluster that cannot exist; a missing answer must not read as one.
        prom = healthy_cluster(**{infra.Q_NODE_READY: vector([])})
        body = get_infra(prom, monkeypatch)
        assert body["nodes"] is None and "nodes" in body["unavailable"]
        assert body["kube"] is None  # its node counts would be invented

    @pytest.mark.parametrize(
        "payload",
        [
            {"status": "error", "errorType": "bad_data", "error": "parse error"},
            {"status": "success", "data": {"resultType": "matrix", "result": []}},
            {"status": "success", "data": {}},
            {"status": "success"},
            [],
            None,
            "not json",
        ],
    )
    def test_a_malformed_answer_makes_the_part_unavailable(self, monkeypatch, payload):
        prom = healthy_cluster(**{infra.Q_PODS_BY_PHASE: payload})
        body = get_infra(prom, monkeypatch)
        assert body["kube"] is None and "kube" in body["unavailable"]

    @pytest.mark.parametrize("value", ["NaN", "+Inf", "-Inf", "abc", ""])
    def test_a_non_numeric_value_is_not_a_number(self, monkeypatch, value):
        prom = healthy_cluster(**{infra.Q_PODS_BY_PHASE: vector([({"phase": "Running"}, value)])})
        body = get_infra(prom, monkeypatch)
        assert body["kube"] is None and "kube" in body["unavailable"]

    def test_the_error_text_of_a_failure_is_never_in_the_response(self, monkeypatch):
        prom = healthy_cluster()
        prom.failing.add(infra.Q_PODS_BY_PHASE)
        response = make_client(prom, monkeypatch).get("/api/v1/infrastructure", headers=AUTH)
        assert "prometheus is down" not in response.text and "ConnectError" not in response.text


# ----------------------------------------------------------------------------- resource metrics

T0 = 1792093800.0  # 19:50:00Z
STEP = 30.0


def series_for(instance_values: dict[str, list[float]]) -> list[tuple[dict[str, str], list[tuple[float, float]]]]:
    return [({"instance": inst}, [(T0 + i * STEP, v) for i, v in enumerate(vals)]) for inst, vals in instance_values.items()]


def uname() -> dict[str, Any]:
    return vector(
        [
            ({"instance": "172.18.0.2:9100", "nodename": "incidentgpt-control-plane"}, 1),
            ({"instance": "172.18.0.3:9100", "nodename": "incidentgpt-worker"}, 1),
        ]
    )


def metrics_prom(**ranges) -> FakeProm:
    defaults = {
        infra.Q_CPU_PERCENT: matrix(series_for({"172.18.0.2:9100": [10.04, 20.0, 30.0], "172.18.0.3:9100": [50.0, 60.0, 70.0]})),
        infra.Q_MEMORY_PERCENT: matrix(series_for({"172.18.0.2:9100": [40.0, 41.0, 42.0], "172.18.0.3:9100": [80.0, 81.0, 82.0]})),
        infra.Q_NET_RX_BYTES: matrix([({}, [(T0, 2_000_000.0), (T0 + STEP, 4_000_000.0), (T0 + 2 * STEP, 6_000_000.0)])]),
        infra.Q_NET_TX_BYTES: matrix([({}, [(T0, 1_000_000.0), (T0 + STEP, 1_500_000.0), (T0 + 2 * STEP, 500_000.0)])]),
        infra.Q_NET_ERRORS: matrix([({}, [(T0, 0.0), (T0 + STEP, 0.25), (T0 + 2 * STEP, 0.0)])]),
    }
    defaults.update(ranges)
    return FakeProm(instant={infra.Q_NODE_NAMES: uname()}, ranges=defaults)


def get_metrics(prom: FakeProm, monkeypatch, query: str = "") -> dict[str, Any]:
    response = make_client(prom, monkeypatch).get(f"/api/v1/metrics/resources{query}", headers=AUTH)
    assert response.status_code == 200, response.text
    return response.json()


class TestResourceMetrics:
    def test_cpu_per_node_aligned_by_time_and_named_by_node(self, monkeypatch):
        body = get_metrics(metrics_prom(), monkeypatch)
        cpu = body["cpu"]
        assert cpu["nodes"] == ["incidentgpt-control-plane", "incidentgpt-worker"]
        assert [p["values"] for p in cpu["points"]] == [
            {"incidentgpt-control-plane": 10.0, "incidentgpt-worker": 50.0},
            {"incidentgpt-control-plane": 20.0, "incidentgpt-worker": 60.0},
            {"incidentgpt-control-plane": 30.0, "incidentgpt-worker": 70.0},
        ]
        assert cpu["points"][0]["t"] == "2026-10-15T19:50:00Z"
        assert cpu["points"][1]["t"] == "2026-10-15T19:50:30Z"

    def test_memory_per_node(self, monkeypatch):
        memory = get_metrics(metrics_prom(), monkeypatch)["memory"]
        assert memory["points"][-1]["values"] == {"incidentgpt-control-plane": 42.0, "incidentgpt-worker": 82.0}

    def test_network_is_megabytes_per_second_and_errors_per_second(self, monkeypatch):
        network = get_metrics(metrics_prom(), monkeypatch)["network"]
        assert [(p["rx_mb_s"], p["tx_mb_s"], p["errors_per_s"]) for p in network] == [
            (2.0, 1.0, 0.0),
            (4.0, 1.5, 0.25),
            (6.0, 0.5, 0.0),
        ]

    def test_the_network_query_leaves_out_loopback_and_virtual_devices(self):
        for query in (infra.Q_NET_RX_BYTES, infra.Q_NET_TX_BYTES, infra.Q_NET_ERRORS):
            assert 'device!~"lo|veth.*' in query

    def test_percentages_are_clamped_to_0_100(self, monkeypatch):
        prom = metrics_prom(**{infra.Q_CPU_PERCENT: matrix(series_for({"172.18.0.2:9100": [-0.3, 100.7, 55.55]}))})
        values = [p["values"]["incidentgpt-control-plane"] for p in get_metrics(prom, monkeypatch)["cpu"]["points"]]
        assert values[0] == 0.0 and values[1] == 100.0 and values[2] in (55.5, 55.6)

    def test_a_node_missing_from_the_name_map_keeps_its_instance_label(self, monkeypatch):
        prom = metrics_prom(**{infra.Q_CPU_PERCENT: matrix(series_for({"172.18.0.9:9100": [1.0, 2.0, 3.0]}))})
        assert get_metrics(prom, monkeypatch)["cpu"]["nodes"] == ["172.18.0.9:9100"]

    def test_the_name_map_failing_does_not_blank_the_metrics(self, monkeypatch):
        prom = metrics_prom()
        prom.failing.add(infra.Q_NODE_NAMES)
        body = get_metrics(prom, monkeypatch)
        assert body["cpu"]["nodes"] == ["172.18.0.2:9100", "172.18.0.3:9100"]

    def test_the_window_and_step(self, monkeypatch):
        body = get_metrics(metrics_prom(), monkeypatch)
        assert (body["minutes"], body["step_seconds"]) == (30, 30)
        assert get_metrics(metrics_prom(), monkeypatch, "?minutes=1")["step_seconds"] == 15
        assert get_metrics(metrics_prom(), monkeypatch, "?minutes=180")["step_seconds"] == 180

    def test_the_range_queries_ask_for_the_requested_window(self, monkeypatch):
        calls: list[tuple[datetime.datetime, datetime.datetime, str]] = []
        prom = metrics_prom()
        original = prom.query_range

        def recording(query, start, end, step="15s"):
            calls.append((start, end, step))
            return original(query, start, end, step)

        prom.query_range = recording
        get_metrics(prom, monkeypatch, "?minutes=60")
        assert calls
        assert all(end == NOW and end - start == datetime.timedelta(minutes=60) and step == "60s" for start, end, step in calls)

    @pytest.mark.parametrize("minutes", ["0", "181", "-5", "abc", ""])
    def test_minutes_is_bounded(self, monkeypatch, minutes):
        response = make_client(metrics_prom(), monkeypatch).get(f"/api/v1/metrics/resources?minutes={minutes}", headers=AUTH)
        assert response.status_code == 422


class TestResourceMetricsNeverInventData:
    def test_one_failed_query_nulls_only_its_own_part(self, monkeypatch):
        prom = metrics_prom()
        prom.failing.add(infra.Q_MEMORY_PERCENT)
        body = get_metrics(prom, monkeypatch)
        assert body["memory"] is None and "memory" in body["unavailable"]
        assert body["cpu"] is not None and body["network"] is not None

    def test_network_needs_all_three_series_or_it_is_null(self, monkeypatch):
        prom = metrics_prom()
        prom.failing.add(infra.Q_NET_ERRORS)
        body = get_metrics(prom, monkeypatch)
        assert body["network"] is None and "network" in body["unavailable"]

    def test_no_series_is_unavailable_not_an_empty_chart(self, monkeypatch):
        body = get_metrics(metrics_prom(**{infra.Q_CPU_PERCENT: matrix([])}), monkeypatch)
        assert body["cpu"] is None and "cpu" in body["unavailable"]

    def test_prometheus_down_is_a_200_with_everything_null(self, monkeypatch):
        prom = metrics_prom()
        prom.failing = set(prom.ranges)
        body = get_metrics(prom, monkeypatch)
        assert body["cpu"] is None and body["memory"] is None and body["network"] is None
        assert sorted(body["unavailable"]) == ["cpu", "memory", "network"]

    @pytest.mark.parametrize("value", ["NaN", "+Inf", "-Inf", "abc"])
    def test_non_numeric_points_are_dropped_never_zeroed(self, monkeypatch, value):
        prom = metrics_prom(**{infra.Q_CPU_PERCENT: matrix([({"instance": "172.18.0.2:9100"}, [(T0, 10.0), (T0 + STEP, value), (T0 + 2 * STEP, 30.0)])])})
        points = get_metrics(prom, monkeypatch)["cpu"]["points"]
        assert [p["values"]["incidentgpt-control-plane"] for p in points] == [10.0, 30.0]
        assert len(points) == 2  # the bad timestamp has no point at all

    def test_a_malformed_answer_is_unavailable(self, monkeypatch):
        prom = metrics_prom(**{infra.Q_CPU_PERCENT: {"status": "error"}})
        assert get_metrics(prom, monkeypatch)["cpu"] is None


# ----------------------------------------------------------------------------- access


class TestAccess:
    @pytest.mark.parametrize("path", ["/api/v1/infrastructure", "/api/v1/metrics/resources"])
    def test_they_need_the_service_token_like_every_other_v1_route(self, monkeypatch, path):
        client = make_client(healthy_cluster(), monkeypatch)
        assert client.get(path).status_code == 401
        assert client.get(path, headers={"Authorization": "Bearer " + "x" * 48}).status_code == 401
        assert client.get(path, headers=AUTH).status_code == 200

    @pytest.mark.parametrize("path", ["/api/v1/infrastructure", "/api/v1/metrics/resources"])
    def test_they_are_read_only_and_never_cached(self, monkeypatch, path):
        client = make_client(healthy_cluster(), monkeypatch)
        for method in ("post", "put", "patch", "delete"):
            assert getattr(client, method)(path, headers=AUTH).status_code == 405
        assert client.get(path, headers=AUTH).headers["cache-control"] == "no-store"
