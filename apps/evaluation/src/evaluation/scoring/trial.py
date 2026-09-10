"""Scoring a single trial against its ground truth.

Abstention is scored as its own outcome, never folded into "wrong".
They are different failures with different consequences: a system that
declines to diagnose is behaving as designed under weak evidence,
while a system that names the wrong cause sends an engineer down the
wrong path. Collapsing them would hide exactly the behaviour the
negative-control trials are meant to measure.
"""
from __future__ import annotations

from typing import Any

from evaluation.scoring.labels import matches_ground_truth

PASS = "PASS"
FAIL = "FAIL"
ABSTAINED = "ABSTAINED"
NO_DETECTION = "NO_DETECTION"


def score_trial(
    ground_truth_category: str | None,
    acceptable_labels: tuple[str, ...] | list[str],
    correlation_result: dict[str, Any] | None,
    incidents_opened: int | None = None,
) -> dict[str, Any]:
    """Scores one trial. `incidents_opened` separates two very
    different silences.

    A fault that opened no incident was never put to the correlation
    engine at all, so calling that an abstention credits the system
    with judgement it never exercised: it reads as "declined under weak
    evidence" when what happened is "never noticed". The unknown-fault
    trial recorded exactly that -- a DNS partition ran for five
    minutes, nothing was detected, and the result was filed as an
    abstention, which is the very behaviour that trial exists to look
    for.

    Detection and diagnosis are separate pipeline stages whose metrics
    the design reports separately. A detection failure hiding inside a
    diagnosis metric defeats that.
    """
    if incidents_opened == 0 and ground_truth_category is not None:
        return {
            "outcome": NO_DETECTION,
            "rca_correct": False,
            "abstained": False,
            "false_positive": False,
            "predicted_category": None,
        }

    result = correlation_result or {}
    decision = result.get("decision", "no_diagnosis")
    predicted = result.get("top_category")
    abstained = decision != "candidate" or predicted is None

    if ground_truth_category is None:
        # Negative control: nothing was injected, so abstaining is the
        # correct answer and any confident diagnosis is a false positive.
        correct = abstained
        return {
            "outcome": PASS if correct else FAIL,
            "rca_correct": correct,
            "abstained": abstained,
            "false_positive": not abstained,
            "predicted_category": predicted,
        }

    if abstained:
        return {
            "outcome": ABSTAINED,
            "rca_correct": False,
            "abstained": True,
            "false_positive": False,
            "predicted_category": None,
        }

    labels = acceptable_labels or (ground_truth_category,)
    correct = matches_ground_truth(predicted, labels)
    return {
        "outcome": PASS if correct else FAIL,
        "rca_correct": correct,
        "abstained": False,
        "false_positive": False,
        "predicted_category": predicted,
    }
