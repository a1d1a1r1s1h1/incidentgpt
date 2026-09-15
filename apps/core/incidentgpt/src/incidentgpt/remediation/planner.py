"""Remediation Planner: category -> candidate action(s).

Deterministic-first, per the design spec -- an LLM (Phase 2+) may
later narrow between multiple viable candidates or derive a parameter,
but it cannot express an action outside catalog.py, and until that
stage exists this module makes the same choice itself with a fixed
rule: prefer the reversible fix (rollback) over the disruptive one
(restart) whenever the evidence already points at a specific change to
undo. Every candidate this module can propose, and every category it
deliberately proposes nothing for, is drawn from the "Known
remediations" section already committed in that category's runbook
(knowledge/runbooks/<category>/runbook.md) -- this is that text
encoded as a lookup, not an independent judgment call.

Two categories -- network_latency and dependency_outage -- return no
candidates at all. Their runbooks are explicit that the obvious
action (restart the symptomatic pod) actively harms the situation: it
moves an unrelated victim rather than fixing anything, or destroys the
evidence of which service was actually failing. A planner that filled
those in anyway to always have something to recommend would be adding
exactly the confident-wrong-value failure this project keeps finding
elsewhere.
"""
from __future__ import annotations

from typing import Any, Callable

from incidentgpt.correlation.rules import feature_value
from incidentgpt.remediation.catalog import (
    MAX_REPLICAS,
    RESTART_POD,
    RISK_LEVELS,
    ROLLBACK_DEPLOYMENT,
    SCALE_REPLICAS,
    SCALE_STEP,
)

CandidateBuilder = Callable[[dict[str, Any], dict[str, Any]], list[dict[str, Any]]]


def _target(scope: dict[str, Any]) -> str | None:
    return scope.get("deployment")


def _had_a_correlated_deploy(evidence_summary: dict[str, Any]) -> bool:
    return bool(feature_value(evidence_summary, "recent_deploy_diff"))


def _restart_candidate(scope: dict[str, Any]) -> dict[str, Any]:
    return {
        "action": RESTART_POD,
        "target": _target(scope),
        "parameters": {},
        "risk_level": RISK_LEVELS[RESTART_POD],
        "rationale": (
            "Restarting clears the immediate condition. This does not "
            "confirm the diagnosis or address why it happened -- "
            "restart success and diagnosis correctness are recorded "
            "separately -- and recurrence is expected if the "
            "underlying cause is not also fixed."
        ),
    }


def _rollback_candidate(scope: dict[str, Any], reason: str) -> dict[str, Any]:
    return {
        "action": ROLLBACK_DEPLOYMENT,
        "target": _target(scope),
        "parameters": {},  # the previous-good revision is resolved at execution time
        "risk_level": RISK_LEVELS[ROLLBACK_DEPLOYMENT],
        "rationale": reason,
    }


def _scale_candidate(scope: dict[str, Any]) -> dict[str, Any]:
    # Absent a fresher reading, 1 is the conservative assumption: it
    # proposes the smallest step rather than inferring headroom that
    # may not exist. The orchestration layer that calls this is
    # expected to have populated current_replicas from a live read
    # taken close to plan time; the Policy Engine re-checks the bound
    # against live state again before anything is applied.
    current = scope.get("current_replicas", 1)
    target = min(current + SCALE_STEP, MAX_REPLICAS)
    return {
        "action": SCALE_REPLICAS,
        "target": _target(scope),
        "parameters": {"current_replicas": current, "target_replicas": target},
        "risk_level": RISK_LEVELS[SCALE_REPLICAS],
        "rationale": (
            f"Spreads load across more replicas ({current} -> {target}, "
            f"capped at {MAX_REPLICAS}). Scaling only ever goes up: a "
            "remediation is not the place to also be removing capacity."
        ),
    }


def _memory_exhaustion(scope: dict[str, Any], evidence_summary: dict[str, Any]) -> list[dict[str, Any]]:
    restart = _restart_candidate(scope)
    rollback = _rollback_candidate(
        scope,
        "A deployment changed this workload's spec shortly before the "
        "OOM kill. Restarting would only clear the symptom of a change "
        "that is still in place; rolling back undoes the change itself.",
    )
    if _had_a_correlated_deploy(evidence_summary):
        return [rollback, restart]
    return [restart]


def _cpu_throttling(scope: dict[str, Any], evidence_summary: dict[str, Any]) -> list[dict[str, Any]]:
    scale = _scale_candidate(scope)
    rollback = _rollback_candidate(
        scope,
        "A deployment changed this workload's spec shortly before "
        "throttling began -- likely a lowered CPU limit or raised "
        "demand. Scaling out spreads the same problem across more "
        "pods rather than addressing the change that caused it.",
    )
    if _had_a_correlated_deploy(evidence_summary):
        return [rollback, scale]
    return [scale]


def _failed_deployment(scope: dict[str, Any], evidence_summary: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        _rollback_candidate(
            scope,
            "The previous revision was known-good. Rolling back to it "
            "restores service; it does not fix whatever the failed "
            "deployment was meant to deliver, so what changed should "
            "be recorded before the same change is attempted again.",
        )
    ]


def _no_safe_action(_scope: dict[str, Any], _evidence_summary: dict[str, Any]) -> list[dict[str, Any]]:
    return []


# category -> reason shown when its builder returns nothing. Looked up
# separately from the builder so the wording can differ per category --
# "nothing to fix here" and "the fix lives on a dependency you don't
# own" are different findings, not the same empty result.
_NO_ACTION_REASONS: dict[str, str] = {
    "network_latency": (
        "The runbook for network_latency is explicit that restarting the "
        "symptomatic pod moves the problem rather than fixing it. The "
        "affected layer (pod, node, or service mesh) has to be identified "
        "and treated directly -- outside this catalog in v1."
    ),
    "dependency_outage": (
        "The fault lives in a dependency this service does not own. "
        "Restarting the caller does not fix a broken callee, and "
        "destroys the evidence of which service was actually failing."
    ),
}

CATEGORY_BUILDERS: dict[str, CandidateBuilder] = {
    "memory_exhaustion": _memory_exhaustion,
    "cpu_throttling": _cpu_throttling,
    "failed_deployment": _failed_deployment,
    "network_latency": _no_safe_action,
    "dependency_outage": _no_safe_action,
}


def _no_plan(category: str | None, reason: str) -> dict[str, Any]:
    return {
        "action": None,
        "target": None,
        "parameters": {},
        "rationale": None,
        "risk_level": None,
        "category": category,
        "alternatives": [],
        "no_action_reason": reason,
    }


def plan_remediation(
    category: str | None,
    scope: dict[str, Any],
    evidence_summary: dict[str, Any] | None,
) -> dict[str, Any]:
    """The plan a human would review, or an explicit reason there isn't
    one. Never raises, and never returns an action this module did not
    itself choose from catalog.py -- a category with no builder gets
    no plan rather than a default one.
    """
    evidence_summary = evidence_summary or {}

    if category is None:
        return _no_plan(None, "No diagnosis has been reached yet; there is nothing to plan against.")

    builder = CATEGORY_BUILDERS.get(category)
    if builder is None:
        return _no_plan(
            category,
            f"'{category}' is not in the remediation catalog. This is not "
            "evidence remediation failed -- it means no automated action "
            "has been defined for this category yet.",
        )

    candidates = builder(scope, evidence_summary)
    if not candidates:
        return _no_plan(category, _NO_ACTION_REASONS[category])

    top, *rest = candidates
    return {
        "action": top["action"],
        "target": top["target"],
        "parameters": top["parameters"],
        "rationale": top["rationale"],
        "risk_level": top["risk_level"],
        "category": category,
        "alternatives": [
            {"action": c["action"], "risk_level": c["risk_level"], "rationale": c["rationale"]}
            for c in rest
        ],
        "no_action_reason": None,
    }
