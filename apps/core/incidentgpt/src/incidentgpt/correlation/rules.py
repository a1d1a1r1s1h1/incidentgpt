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
    """
    error_delta = feature_value(summary, "error_rate_delta")
    if error_delta is not None and error_delta > 0.5:
        return 0.0
    return ramp(feature_value(summary, "p99_latency_delta"), 0.25, 1.0)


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

RULES: dict[str, tuple[Signal, ...]] = {
    "memory_exhaustion": MEMORY_EXHAUSTION_SIGNALS,
    "cpu_throttling": CPU_THROTTLING_SIGNALS,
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
