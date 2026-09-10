"""Deterministic root-cause rule signatures.

Each rule scores a failure category as a weighted sum of independent
signals over the evidence summary. Signals carry *positive* evidence
only -- a category never earns points for the absence of a competing
category's evidence -- so a score stays readable as "how much evidence
supports this category", and discrimination between categories happens
through ranking rather than mutual penalties.

The output is a `hypothesis_score`, deliberately not a "confidence":
it is an unnormalized weighted sum, not a calibrated probability. A
0.9 here makes no claim to being right 90% of the time. Calibrating
these scores against empirical outcomes is a separate evaluation
dimension, only possible once labelled trials exist.

Graded signals use a ramp rather than a step so borderline evidence
produces a borderline score instead of flipping a full weight on at an
arbitrary cutoff.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable


@dataclass(frozen=True)
class Signal:
    name: str
    weight: float
    # Features whose evidence_refs back this signal, so a firing signal
    # carries its sources through to the ranked hypothesis.
    features: tuple[str, ...]
    activation: Callable[[dict[str, Any]], float]


def feature_value(summary: dict[str, Any], feature: str) -> Any:
    return (summary.get(feature) or {}).get("value")


def ramp(value: float | None, low: float, high: float) -> float:
    """Linear 0->1 activation between low and high, clamped."""
    if value is None:
        return 0.0
    if high <= low:
        return 1.0 if value >= high else 0.0
    return max(0.0, min(1.0, (value - low) / (high - low)))


def _oom_killed(summary: dict[str, Any]) -> float:
    return 1.0 if (feature_value(summary, "oom_killed_count") or 0) > 0 else 0.0


def _memory_pressure(summary: dict[str, Any]) -> float:
    return ramp(feature_value(summary, "memory_peak_ratio"), 0.75, 0.95)


def _restart_spike(summary: dict[str, Any]) -> float:
    return ramp(feature_value(summary, "restart_delta"), 0.0, 2.0)


def _cpu_throttling(summary: dict[str, Any]) -> float:
    """Ramp starts above the cluster's healthy baseline, not at zero.

    Calibrated against observed non-fault behaviour: the demo services
    run on a deliberately tight 250m CPU limit, and a *healthy* pod
    under load already throttles around 0.29-0.39. Ramping from 0.10
    scored those pods ~0.36 -- over the abstention threshold -- which
    would have manufactured cpu_throttling false positives on
    negative-control trials. Routine limit-induced throttling must
    score zero; only throttling well past the baseline is a root cause.

    Like the abstention threshold, this bound is environment-dependent
    and must be frozen before the held-out evaluation set is run.
    """
    return ramp(feature_value(summary, "cpu_throttled_pct"), 0.50, 0.90)


def _cpu_at_limit(summary: dict[str, Any]) -> float:
    return ramp(feature_value(summary, "cpu_usage_ratio"), 0.80, 1.00)


def _latency_degraded_without_errors(summary: dict[str, Any]) -> float:
    """Degraded latency *without* a matching error spike.

    Latency plus errors looks like something failing; latency without
    errors is the shape throttling makes, which is why the design's
    CPU-throttling signature is worded that way.

    Both error sources are consulted, not only the log-derived one.
    They fail independently: a partitioned dependency makes the
    caller's outbound calls fail, which traces record as erroring
    client spans, while the application may log nothing matching an
    error pattern. Reading `error_rate_delta` alone in exactly that
    case, this signal concluded "latency, and no errors" while the
    traces said every erroring trace had failed downstream -- handing
    network_latency 0.19 it had not earned, enough for a 0.54 that
    out-ranked the correct dependency_outage at 0.45.

    A non-None `downstream_error_origin` means erroring traces exist in
    the window at all, whatever their origin, so it is its presence
    that disqualifies this signal rather than its value.
    """
    error_delta = feature_value(summary, "error_rate_delta")
    if error_delta is not None and error_delta > 0.5:
        return 0.0
    if feature_value(summary, "downstream_error_origin") is not None:
        return 0.0
    return ramp(feature_value(summary, "p99_latency_delta"), 0.25, 1.0)


def _latency_wait_dominates(summary: dict[str, Any]) -> float:
    """Time spent waiting on a downstream call, not computing locally.

    This is the signal that separates network latency from CPU
    throttling: both raise p99, but a throttled service is busy and a
    network-delayed one is blocked. Below 0.50 the caller is doing most
    of the work itself, so it earns nothing here.
    """
    return ramp(feature_value(summary, "downstream_latency_share"), 0.50, 0.85)


def _downstream_slow_but_healthy(summary: dict[str, Any]) -> float:
    """The dependency answers -- just slowly.

    A slow-and-succeeding downstream is network latency; a
    slow-and-failing one is a dependency outage. `downstream_error_origin`
    is None when nothing errored at all, which is the ordinary
    network-delay case, so None counts here while a measured downstream
    error origin does not.
    """
    share = feature_value(summary, "downstream_latency_share")
    if share is None or share < 0.50:
        return 0.0
    origin = feature_value(summary, "downstream_error_origin")
    return 1.0 if origin is None or origin < 0.20 else 0.0


def _downstream_errors_dominate(summary: dict[str, Any]) -> float:
    return ramp(feature_value(summary, "downstream_error_origin"), 0.30, 0.80)


def _dependency_error_correlation(summary: dict[str, Any]) -> float:
    return 1.0 if feature_value(summary, "dependency_error_correlation") else 0.0


def _error_rate_spike(summary: dict[str, Any]) -> float:
    return ramp(feature_value(summary, "error_rate_delta"), 0.50, 3.00)


def _deploy_in_incident_window(summary: dict[str, Any]) -> float:
    """A spec change is only a suspect if it landed inside the window
    under investigation -- last week's rollout explains nothing."""
    feature = summary.get("recent_deploy_diff") or {}
    if not feature.get("value"):
        return 0.0
    return 1.0 if (feature.get("detail") or {}).get("within_incident_window") else 0.3


def _deploy_precedes_symptom(summary: dict[str, Any]) -> float:
    """Full weight when the first symptom follows the rollout closely,
    decaying to nothing by ten minutes.

    A negative lag scores zero, and that asymmetry is the point: a
    symptom that started *before* the rollout cannot have been caused
    by it, however close together the two happen to be.
    """
    lag = feature_value(summary, "deploy_symptom_lag_seconds")
    if lag is None or lag < 0:
        return 0.0
    return 1.0 - ramp(lag, 120.0, 600.0)


def _container_start_failures(summary: dict[str, Any]) -> float:
    return ramp(feature_value(summary, "container_start_failures"), 0.0, 2.0)


MEMORY_EXHAUSTION_SIGNALS: tuple[Signal, ...] = (
    Signal("oom_killed", 0.45, ("oom_killed_count",), _oom_killed),
    Signal("memory_pressure", 0.35, ("memory_peak_ratio",), _memory_pressure),
    Signal("restart_spike", 0.20, ("restart_delta",), _restart_spike),
)

CPU_THROTTLING_SIGNALS: tuple[Signal, ...] = (
    Signal("cpu_throttling", 0.50, ("cpu_throttled_pct",), _cpu_throttling),
    Signal("cpu_at_limit", 0.30, ("cpu_usage_ratio",), _cpu_at_limit),
    Signal(
        "latency_degraded_without_errors",
        0.20,
        ("p99_latency_delta", "error_rate_delta"),
        _latency_degraded_without_errors,
    ),
)

NETWORK_LATENCY_SIGNALS: tuple[Signal, ...] = (
    Signal(
        "latency_degraded_without_errors",
        0.40,
        ("p99_latency_delta", "error_rate_delta"),
        _latency_degraded_without_errors,
    ),
    Signal(
        "wait_dominates_compute", 0.35, ("downstream_latency_share",), _latency_wait_dominates
    ),
    Signal(
        "downstream_slow_but_healthy",
        0.25,
        ("downstream_latency_share", "downstream_error_origin"),
        _downstream_slow_but_healthy,
    ),
)

DEPENDENCY_OUTAGE_SIGNALS: tuple[Signal, ...] = (
    Signal(
        "downstream_errors_dominate",
        0.45,
        ("downstream_error_origin",),
        _downstream_errors_dominate,
    ),
    Signal(
        "dependency_error_correlation",
        0.30,
        ("dependency_error_correlation",),
        _dependency_error_correlation,
    ),
    Signal("error_rate_spike", 0.25, ("error_rate_delta",), _error_rate_spike),
)

# Weighted so the mere existence of a rollout cannot reach a diagnosis
# by itself. At an even 0.35 it did: a deploy inside the window, no
# start failures, and a symptom that *predated* the change still
# scored exactly the abstention threshold. "Something was deployed" is
# circumstantial -- deployments are routine and most of them are fine
# -- so the two causal signals carry the weight instead. Unlike the CPU
# ramp this bound is environment-independent, but it is frozen on the
# same terms: set before the held-out evaluation, never after seeing it.
FAILED_DEPLOYMENT_SIGNALS: tuple[Signal, ...] = (
    Signal("deploy_in_incident_window", 0.25, ("recent_deploy_diff",), _deploy_in_incident_window),
    Signal(
        "deploy_precedes_symptom",
        0.40,
        ("deploy_symptom_lag_seconds",),
        _deploy_precedes_symptom,
    ),
    Signal(
        "container_start_failures",
        0.35,
        ("container_start_failures",),
        _container_start_failures,
    ),
)

RULES: dict[str, tuple[Signal, ...]] = {
    "memory_exhaustion": MEMORY_EXHAUSTION_SIGNALS,
    "cpu_throttling": CPU_THROTTLING_SIGNALS,
    "network_latency": NETWORK_LATENCY_SIGNALS,
    "dependency_outage": DEPENDENCY_OUTAGE_SIGNALS,
    "failed_deployment": FAILED_DEPLOYMENT_SIGNALS,
}


def score_category(summary: dict[str, Any], signals: tuple[Signal, ...]) -> dict[str, Any]:
    """Returns the score, the refs backing it, and which signals fired.

    Reporting the individual signals is what keeps a score explainable:
    "0.77" alone is not evidence, "OOMKilled at full weight plus
    partial memory pressure" is.
    """
    total = 0.0
    fired: list[dict[str, Any]] = []
    refs: list[str] = []

    for signal in signals:
        activation = signal.activation(summary)
        if activation <= 0:
            continue
        contribution = signal.weight * activation
        total += contribution
        fired.append(
            {
                "name": signal.name,
                "activation": round(activation, 4),
                "contribution": round(contribution, 4),
            }
        )
        for feature in signal.features:
            for ref in (summary.get(feature) or {}).get("evidence_refs", []):
                if ref not in refs:
                    refs.append(ref)

    return {
        "hypothesis_score": round(min(total, 1.0), 4),
        "supporting_evidence_refs": refs,
        "signals": fired,
    }
