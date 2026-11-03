"""The CPU-throttling alert rule: it exists, it reaches the detector, and it uses the project's own bound.

A trial on 2026-11-03 held payment at 99% throttled periods and no incident opened, because the only detection
that could see CPU trouble was the p95-latency alert, and a throttled demo service still answers in under 250 ms.
These tests pin what makes the new rule work end to end without a cluster: the label the detector fingerprints on,
the route that carries it to Core, and the one threshold the rest of the system already uses for "throttled".
"""
from __future__ import annotations

import pathlib
import re
from typing import Any

import pytest
import yaml
from incidentgpt.verification import engine as verification_engine

K8S = pathlib.Path(__file__).resolve().parents[4] / "infra" / "observability" / "webhook-receiver" / "k8s"


def _load(name: str) -> dict[str, Any]:
    return yaml.safe_load((K8S / name).read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def rule() -> dict[str, Any]:
    document = _load("prometheus-rule-cpu-throttling.yaml")
    assert document["kind"] == "PrometheusRule"
    rules = [r for group in document["spec"]["groups"] for r in group["rules"]]
    (alert,) = [r for r in rules if r.get("alert") == "DemoContainerCpuThrottled"]
    return alert


def test_the_rule_is_picked_up_by_the_prometheus_operator():
    document = _load("prometheus-rule-cpu-throttling.yaml")
    assert document["metadata"]["namespace"] == "monitoring"
    assert document["metadata"]["labels"]["release"] == "kps"  # the label kube-prometheus-stack selects rules by


def test_it_names_the_observation_the_detector_fingerprints_on(rule):
    assert rule["labels"]["failure_family"] == "cpu_throttling"
    assert rule["labels"]["severity"] == "warning"


def test_it_is_grouped_by_pod_so_the_detector_gets_a_workload_and_the_route_gets_a_namespace(rule):
    # The detector reads the `pod` label as the workload of a pod-level alert; Alertmanager routes on `namespace`.
    expr = re.sub(r"\s+", " ", rule["expr"])
    assert "sum by (namespace, pod, container)" in expr
    assert 'namespace="demo"' in expr


def test_the_alertmanager_route_already_carries_it_to_core():
    config = _load("alertmanager-config.yaml")["spec"]
    matchers = {m["name"]: m for m in config["route"]["matchers"]}
    assert matchers["namespace"]["value"] == "demo"
    # Any non-empty failure_family is accepted, so a new failure class needs no change to the route.
    assert matchers["failure_family"]["matchType"] == "=~" and matchers["failure_family"]["value"] == ".+"
    urls = [c["url"] for receiver in config["receivers"] for c in receiver.get("webhookConfigs", [])]
    assert any(url.endswith("/internal/incidents/trigger") for url in urls)


def test_it_uses_the_projects_own_throttling_bound_not_a_second_number(rule):
    expr = re.sub(r"\s+", " ", rule["expr"]).strip()
    threshold = float(re.search(r"\)\s*>\s*([0-9.]+)\s*$", expr).group(1))
    assert threshold == verification_engine.CPU_THROTTLE_RECOVERY_BOUND == 0.5


def test_it_reads_the_cfs_series_and_guards_an_idle_container_against_dividing_by_zero(rule):
    expr = rule["expr"]
    assert "container_cpu_cfs_throttled_periods_total" in expr
    assert "container_cpu_cfs_periods_total" in expr
    assert "clamp_min(" in expr


def test_it_waits_long_enough_not_to_fire_on_a_blip_and_short_enough_to_catch_a_five_minute_fault(rule):
    assert rule["for"] == "30s"
