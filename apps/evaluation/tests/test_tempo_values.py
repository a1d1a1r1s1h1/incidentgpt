"""Tempo must survive the search bursts a trial causes (docs/experiments/evaluation-validity.md, section 10).

During TRIAL-7007 of pilot P2, two incidents enriching at once and the harness's snapshot freeze searched Tempo
together. Its working set went from 272 MiB to the 1536 MiB limit in about a minute, it was throttled to the 1-CPU
limit while it fought for memory, its `/ready` probe timed out, and the kubelet killed it. Its searches failed for
ninety seconds and the trial's trace-derived evidence was missing.

These values are the apparatus the trials are measured with. They are pinned here so that a later tidy-up cannot lower
them without meeting the reason.
"""
from __future__ import annotations

import pathlib

import yaml

VALUES = pathlib.Path(__file__).resolve().parents[3] / "infra" / "observability" / "tempo-values.yaml"


def _tempo() -> dict:
    return yaml.safe_load(VALUES.read_text(encoding="utf-8"))["tempo"]


def _mebibytes(quantity: str) -> int:
    assert quantity.endswith("Mi"), f"expected a Mi quantity, got {quantity}"
    return int(quantity[:-2])


def test_the_memory_limit_leaves_room_for_a_search_burst_of_about_a_gigabyte():
    # Observed: 272 MiB to 1534 MiB (the old 1536 MiB limit) in about a minute.
    assert _mebibytes(_tempo()["resources"]["limits"]["memory"]) >= 3072


def test_the_cpu_limit_is_not_the_single_core_it_saturated_during_the_stall():
    limit = _tempo()["resources"]["limits"]["cpu"]
    millicores = int(limit[:-1]) if limit.endswith("m") else int(float(limit) * 1000)
    assert millicores >= 2000


def test_what_scheduling_reserves_is_unchanged_so_the_cluster_is_not_re_packed():
    requests = _tempo()["resources"]["requests"]
    assert requests == {"cpu": "100m", "memory": "512Mi"}


def test_a_busy_tempo_is_not_killed_or_pulled_from_the_service_for_a_slow_answer():
    # A readiness failure removes the endpoint, which is what made searches fail with "no endpoints available".
    for probe in ("livenessProbe", "readinessProbe"):
        settings = _tempo()[probe]
        assert settings["timeoutSeconds"] >= 15, probe
        assert settings["failureThreshold"] >= 6, probe


def test_the_probes_still_ask_the_same_question_so_a_real_hang_is_still_caught():
    for probe in ("livenessProbe", "readinessProbe"):
        assert _tempo()[probe]["httpGet"] == {"path": "/ready", "port": 3200}, probe
