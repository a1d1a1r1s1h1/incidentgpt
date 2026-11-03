"""Verification asks where the throttling ended up, not whether it was ever high.

Training trial 5 scaled `payment` from one replica to two. The stressed pod had already recovered (0.00 for the
whole window), but the new replica's first minute is a startup burst of CPU: one throttled sample of 0.85 at the
start of its life. Verification took the highest value across every pod and sample, saw 0.85, and recorded a
permanent `verification_failed` for a fix that had nothing wrong with it.

A diagnosis is scored on the peak (what the incident reached). A verification is a different question, so it
reads each pod's latest reading.
"""
from __future__ import annotations

import datetime

import pytest
from incidentgpt.context import evidence
from incidentgpt.context.schemas import RawEvidence
from incidentgpt.verification import engine as verification_engine

UTC = datetime.timezone.utc
START = datetime.datetime(2026, 11, 3, 18, 41, 4, tzinfo=UTC)
END = START + datetime.timedelta(seconds=247)
FIRST_SAMPLE = 1793731290  # 18:41:30Z


def _matrix(pods: dict[str, list[object]]) -> dict:
    return {
        "status": "success",
        "data": {
            "resultType": "matrix",
            "result": [
                {"metric": {"pod": pod}, "values": [[FIRST_SAMPLE + 15 * i, str(v)] for i, v in enumerate(values)]}
                for pod, values in pods.items()
            ],
        },
    }


def _metrics(pods: dict[str, list[object]]) -> dict:
    return {"cpu_throttled_pct": _matrix(pods)}


def _summary(pods: dict[str, list[object]], *, end_of_window: bool) -> dict:
    return evidence.build_evidence_summary(
        RawEvidence(metrics=_metrics(pods)), START, START, END, end_of_window=end_of_window
    )


def _recovered(summary: dict) -> bool:
    return verification_engine.SYMPTOM_RECOVERY["cpu_throttling"](summary)


# What trial 5 saw: the stressed pod at 0, and a new replica with one startup sample.
TRIAL_5 = {"payment-stressed": [0.0] * 19, "payment-new": [0.85] + [0.0] * 18}


def test_a_new_replicas_startup_burst_is_the_peak_but_not_where_it_ended():
    assert evidence.extract_cpu_throttled_pct(_metrics(TRIAL_5))["value"] == pytest.approx(0.85)
    assert evidence.extract_cpu_throttled_pct(_metrics(TRIAL_5), end_of_window=True)["value"] == 0.0


def test_the_peak_would_have_failed_trial_5_and_the_end_of_the_window_passes_it():
    assert _recovered(_summary(TRIAL_5, end_of_window=False)) is False  # what was recorded, wrongly
    assert _recovered(_summary(TRIAL_5, end_of_window=True)) is True


def test_a_pod_still_throttled_at_the_end_is_not_recovered():
    still = {"payment-a": [1.0, 1.0, 1.0, 1.0]}

    assert _recovered(_summary(still, end_of_window=True)) is False


def test_one_pod_still_throttled_among_recovered_ones_is_not_recovered():
    pods = {"payment-a": [0.0, 0.0, 0.0], "payment-b": [0.9, 0.95, 0.9]}

    assert _recovered(_summary(pods, end_of_window=True)) is False


def test_throttling_that_stopped_part_way_is_recovered():
    pods = {"payment-a": [1.0, 1.0, 0.9, 0.4, 0.0, 0.0]}

    assert _recovered(_summary(pods, end_of_window=True)) is True


def test_the_bound_is_the_same_one_diagnosis_uses():
    just_under = {"payment-a": [0.49]}
    at_the_bound = {"payment-a": [0.5]}

    assert _recovered(_summary(just_under, end_of_window=True)) is True
    assert _recovered(_summary(at_the_bound, end_of_window=True)) is False


def test_an_idle_pods_nan_sample_is_skipped_and_the_one_before_it_is_used():
    # 0/0 while a container has had no CPU periods: Prometheus returns the string "NaN".
    pods = {"payment-a": [0.9, 0.2, "NaN"]}

    assert evidence.extract_cpu_throttled_pct(_metrics(pods), end_of_window=True)["value"] == pytest.approx(0.2)


def test_a_series_with_nothing_readable_says_nothing():
    pods = {"payment-a": ["NaN", "NaN"]}

    feature = evidence.extract_cpu_throttled_pct(_metrics(pods), end_of_window=True)

    assert feature["value"] is None
    assert feature["evidence_refs"] == []


def test_no_metrics_at_all_is_still_no_value():
    assert evidence.extract_cpu_throttled_pct({}, end_of_window=True)["value"] is None
    assert evidence.extract_cpu_throttled_pct({})["value"] is None


def test_the_default_is_still_the_peak_so_diagnosis_is_unchanged():
    summary = _summary(TRIAL_5, end_of_window=False)

    assert summary["cpu_throttled_pct"]["value"] == pytest.approx(0.85)
