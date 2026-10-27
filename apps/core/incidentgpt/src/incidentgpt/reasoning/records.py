"""The records the AI-diagnosis worker and the settle sweep write into `incidents.diagnosis` (ADR-010).

Pure builders: a model's answer in, the stored record out. The rule they enforce is the one the ADR is built
on. Only a grounded answer becomes the diagnosis. An answer that fails the grounding check becomes a labelled
fallback to the rules; so does a run that produced no answer, a worker that was never going to run, and an
incident nobody answered in time. An abstention is not a fallback: it is the AI's decision, and it stays one.

The record is what `incidentgpt.diagnosis.effective_diagnosis` reads. Schema 1:

    status        diagnosed | proposed | abstained | fallback
    category      the plannable category (diagnosed), or the rules' category (fallback), else null
    proposed_cause   a cause outside the taxonomy (proposed)
    decision, rationale, confidence, grounded, supporting_evidence, contradictory_evidence
    provider, model, prompt_version, generated_at, duration_seconds
    fallback_reason   ai_failed | ungrounded | timeout | not_run (fallback only)
    similar_cases, cases, cases_unavailable   past-incident provenance (ADR-011)
"""
from __future__ import annotations

import datetime
from collections.abc import Mapping
from typing import Any

from incidentgpt.diagnosis import FallbackReason
from incidentgpt.remediation import planner as remediation_planner

SCHEMA = 1
# The model's explanation is shown to people and stored on the incident: bounded, so one runaway answer
# cannot bloat a row or a page.
MAX_RATIONALE = 2000
# The engine's own "the turn ended without a diagnosis" abstention carries this problem. It is a failed run,
# not the AI choosing to abstain.
NO_SUBMISSION = "no diagnosis was submitted"


def _strings(value: Any) -> list[str]:
    return [str(item) for item in value] if isinstance(value, (list, tuple)) else []


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _record(**fields: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "schema": SCHEMA,
        "status": None,
        "category": None,
        "proposed_cause": None,
        "decision": None,
        "rationale": "",
        "confidence": None,
        "grounded": False,
        "supporting_evidence": [],
        "contradictory_evidence": [],
        "provider": None,
        "model": None,
        "prompt_version": None,
        "generated_at": None,
        "duration_seconds": None,
        "fallback_reason": None,
        "similar_cases": [],
        "cases": None,
        "cases_unavailable": None,
    }
    base.update(fields)
    return base


def fallback_record(
    reason: FallbackReason, *, rules_category: str | None, now: datetime.datetime
) -> dict[str, Any]:
    """The rules' answer, labelled with why the AI's is missing."""
    return _record(
        status="fallback", category=rules_category, fallback_reason=reason, generated_at=now.isoformat()
    )


def diagnosis_record(payload: Mapping[str, Any], *, rules_category: str | None) -> dict[str, Any]:
    """The record for one `reason_about` payload."""
    result: Mapping[str, Any] = payload.get("result") or {}
    grounding: Mapping[str, Any] = result.get("grounding") or {}
    provider: Mapping[str, Any] = result.get("provider") or {}
    cases = result.get("cases") if isinstance(result.get("cases"), Mapping) else None
    shared = {
        "decision": result.get("decision"),
        "rationale": str(result.get("rationale") or "")[:MAX_RATIONALE],
        "confidence": _number(result.get("reasoning_confidence")),
        "grounded": grounding.get("grounded") is True,
        "supporting_evidence": _strings(result.get("supporting_evidence")),
        "contradictory_evidence": _strings(result.get("contradictory_evidence")),
        "provider": provider.get("name"),
        "model": provider.get("model"),
        "prompt_version": result.get("prompt_version"),
        "generated_at": payload.get("generated_at"),
        "duration_seconds": _number(payload.get("duration_seconds")),
        "similar_cases": _strings(result.get("similar_cases")),
        "cases": dict(cases) if cases is not None else None,
        "cases_unavailable": cases.get("unavailable") if cases is not None else None,
    }

    def fallback(reason: FallbackReason) -> dict[str, Any]:
        return _record(status="fallback", category=rules_category, fallback_reason=reason, **shared)

    if grounding.get("grounded") is not True:
        # The check failed. If the run produced no answer at all, that is a failed run, not a bad answer.
        problems = _strings(grounding.get("problems"))
        return fallback("ai_failed" if NO_SUBMISSION in problems else "ungrounded")

    decision, selected = result.get("decision"), result.get("selected_hypothesis")
    if decision == "abstain":
        return _record(status="abstained", **shared)
    if decision == "propose_new" and isinstance(selected, str) and selected:
        return _record(status="proposed", proposed_cause=selected, **shared)
    if decision in ("confirm_candidate", "select_alternate") and isinstance(selected, str) and selected:
        return _record(status="diagnosed", category=selected, **shared)
    # A decision that names nothing to act on is not a decision a person can follow.
    return fallback("ungrounded")


def plan_for(
    record: Mapping[str, Any], scope: Mapping[str, Any] | None, evidence_summary: Mapping[str, Any] | None
) -> dict[str, Any]:
    """The plan the record's category calls for: the planner's closed catalogue decides, never the model.
    No category (an abstention, a cause outside the catalogue, no rules conclusion) means no plan."""
    category = record.get("category")
    if isinstance(category, str) and category:
        return remediation_planner.plan_remediation(
            category, dict(scope or {}), dict(evidence_summary) if evidence_summary else None
        )
    return {"action": None, "no_action_reason": "no diagnosis to plan from"}
