"""Accuracy summarization.

Uses a Wilson score interval rather than the normal approximation.
With the trial counts this project can realistically run -- tens, not
thousands -- the normal approximation is badly behaved: it produces
intervals that run past 0 or 1, and collapses to zero width at a 0/N
or N/N pass rate, which would claim certainty from a handful of runs.
Wilson stays inside [0, 1] and keeps a sensible width at the extremes.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

# 95% two-sided.
DEFAULT_Z = 1.959963984540054


@dataclass(frozen=True)
class ProportionSummary:
    successes: int
    trials: int
    proportion: float
    lower: float
    upper: float
    confidence: float


def wilson_interval(successes: int, trials: int, z: float = DEFAULT_Z) -> tuple[float, float]:
    if trials <= 0:
        return (0.0, 1.0)
    if successes < 0 or successes > trials:
        raise ValueError("successes must be between 0 and trials")

    proportion = successes / trials
    denominator = 1.0 + (z**2) / trials
    center = (proportion + (z**2) / (2 * trials)) / denominator
    margin = (
        z
        / denominator
        * math.sqrt(proportion * (1 - proportion) / trials + (z**2) / (4 * trials**2))
    )
    return (max(0.0, center - margin), min(1.0, center + margin))


def summarize_proportion(
    successes: int, trials: int, z: float = DEFAULT_Z, confidence: float = 0.95
) -> ProportionSummary:
    lower, upper = wilson_interval(successes, trials, z)
    return ProportionSummary(
        successes=successes,
        trials=trials,
        proportion=(successes / trials) if trials else 0.0,
        lower=lower,
        upper=upper,
        confidence=confidence,
    )
