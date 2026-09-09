"""Diagnosis label normalization.

Scoring a free-form diagnosis against one literal ground-truth string
would mark "DNS resolution failure" wrong when the label happened to be
"dns_failure". That matters most for the unknown-fault trial, where the
system is explicitly allowed to propose a category outside the
taxonomy, so an equivalent answer must not be punished for wording.
"""
from __future__ import annotations

import re

_SEPARATORS = re.compile(r"[\s\-/]+")


def normalize_label(label: str | None) -> str | None:
    if label is None:
        return None
    collapsed = _SEPARATORS.sub("_", label.strip().lower())
    return re.sub(r"_+", "_", collapsed).strip("_") or None


def matches_ground_truth(
    predicted: str | None, acceptable_labels: tuple[str, ...] | list[str]
) -> bool:
    normalized_prediction = normalize_label(predicted)
    if normalized_prediction is None:
        return False
    return normalized_prediction in {
        normalize_label(label) for label in acceptable_labels if normalize_label(label)
    }
