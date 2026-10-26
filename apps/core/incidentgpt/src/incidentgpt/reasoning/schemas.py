"""Tool schemas for the reasoning turn.

The diagnosis is submitted as a *tool call*, not free text, so the
shape is enforced by the API rather than parsed out of prose. Both
tools are `strict`, which guarantees the arguments validate against
these schemas.

Two deliberate omissions:

- There is no remediation field. The model never proposes an action
  here; remediation is a separate stage so diagnosis correctness and
  remediation correctness stay separately measurable.
- get_evidence takes only a ref, never an incident id. The engine
  binds the incident, so a model cannot reach evidence belonging to a
  different one -- the security boundary is that the model cannot
  express the request, not that we check it afterwards.
"""
from __future__ import annotations

from typing import Any

DECISIONS = ("confirm_candidate", "select_alternate", "propose_new", "abstain")

SUBMIT_DIAGNOSIS_TOOL: dict[str, Any] = {
    "name": "submit_diagnosis",
    "description": (
        "Record your final diagnosis for this incident. Call this exactly once, "
        "after any evidence you need. Cite evidence only by the reference ids "
        "supplied to you."
    ),
    "strict": True,
    "input_schema": {
        "type": "object",
        "additionalProperties": False,
        "required": [
            "decision",
            "selected_hypothesis",
            "alternative_hypothesis",
            "supporting_evidence",
            "contradictory_evidence",
            "reasoning_confidence",
            "needs_more_data",
            "rationale",
        ],
        "properties": {
            "decision": {
                "type": "string",
                "enum": list(DECISIONS),
                "description": (
                    "confirm_candidate: the top-ranked hypothesis is right. "
                    "select_alternate: a different supplied hypothesis is right. "
                    "propose_new: none of the supplied hypotheses fit and the "
                    "evidence points somewhere else. abstain: the evidence does "
                    "not support any diagnosis yet."
                ),
            },
            "selected_hypothesis": {
                "type": ["string", "null"],
                "description": "The category you are diagnosing, or null when abstaining.",
            },
            "alternative_hypothesis": {
                "type": ["string", "null"],
                "description": "The next most plausible cause, or null if there is none.",
            },
            "supporting_evidence": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Evidence reference ids that support your diagnosis.",
            },
            "contradictory_evidence": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "Evidence reference ids that argue against your diagnosis, or "
                    "that you would expect to see if it were wrong. Required "
                    "even when you are confident; an empty list is a claim that "
                    "nothing contradicts it."
                ),
            },
            "reasoning_confidence": {
                "type": "number",
                "description": "Your own confidence, 0 to 1. This is self-reported, not calibrated.",
            },
            "needs_more_data": {
                "type": "boolean",
                "description": "True if a later evidence window would likely change your answer.",
            },
            "rationale": {
                "type": "string",
                "description": "Brief explanation tying the cited evidence to the diagnosis.",
            },
            # Optional (not in `required`): only a model that was shown past incidents has anything to say.
            "similar_cases": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "Ids of the past incidents, from the Past incidents section, that informed your answer. "
                    "Leave empty if none did. A past incident is history, never evidence about this one."
                ),
            },
        },
    },
}

GET_EVIDENCE_TOOL: dict[str, Any] = {
    "name": "get_evidence",
    "description": (
        "Fetch one specific piece of raw evidence by its reference id, when the "
        "summary is not enough to decide. Use sparingly."
    ),
    "strict": True,
    "input_schema": {
        "type": "object",
        "additionalProperties": False,
        "required": ["evidence_ref"],
        "properties": {
            "evidence_ref": {
                "type": "string",
                "description": "One of the evidence reference ids supplied to you.",
            }
        },
    },
}

TOOLS: list[dict[str, Any]] = [GET_EVIDENCE_TOOL, SUBMIT_DIAGNOSIS_TOOL]
