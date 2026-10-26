"""Grounding checks applied to the model's answer.

These run outside the model. A prompt instruction not to invent
reference ids is a request; this is the check. Every cited id must
exist in the incident's real evidence, and a diagnosis citing an id
that was never supplied is treated as ungrounded rather than
accepted -- otherwise a fabricated citation reads exactly like a real
one downstream.

Schema completeness is checked here too, not only citations.
Anthropic's `strict: true` tool use guarantees every required field of
`SUBMIT_DIAGNOSIS_TOOL` is present; a self-hosted model's tool call
carries no such guarantee. A real local-model run omitted
`needs_more_data` and `alternative_hypothesis` entirely rather than
sending null for either -- silent under any `.get()` accessor
downstream, which is exactly the confident-incomplete-answer shape
this project's own postmortems keep finding elsewhere. Checked here,
once, rather than trusted to every caller remembering to check for it.
"""
from __future__ import annotations

from collections.abc import Collection
from typing import Any

from incidentgpt.reasoning.schemas import SUBMIT_DIAGNOSIS_TOOL

CITATION_FIELDS = ("supporting_evidence", "contradictory_evidence")
REQUIRED_DIAGNOSIS_FIELDS = tuple(SUBMIT_DIAGNOSIS_TOOL["input_schema"]["required"])


def find_missing_required_fields(diagnosis: dict[str, Any]) -> list[str]:
    return [field for field in REQUIRED_DIAGNOSIS_FIELDS if field not in diagnosis]


def find_hallucinated_citations(
    diagnosis: dict[str, Any], allowed_refs: list[str] | set[str]
) -> list[str]:
    allowed = set(allowed_refs)
    fabricated: list[str] = []
    for field in CITATION_FIELDS:
        for ref in diagnosis.get(field) or []:
            if ref not in allowed and ref not in fabricated:
                fabricated.append(ref)
    return fabricated


def find_unoffered_cases(
    diagnosis: dict[str, Any], offered_case_ids: Collection[str] | None
) -> list[str]:
    """Past cases the model named that it was never shown (ADR-011). Checked only when the caller says what
    was offered, and only if the model named any: `similar_cases` is optional."""
    if offered_case_ids is None:
        return []
    offered = set(offered_case_ids)
    named: list[str] = []
    for case_id in diagnosis.get("similar_cases") or []:
        if case_id not in offered and case_id not in named:
            named.append(case_id)
    return named


def requires_supporting_evidence(diagnosis: dict[str, Any]) -> bool:
    """A non-abstaining diagnosis has to point at something.

    Abstention is exempt: declining precisely because there is nothing
    to cite is the honest case, not an ungrounded one.
    """
    if diagnosis.get("decision") == "abstain":
        return False
    return not (diagnosis.get("supporting_evidence") or [])


def validate(
    diagnosis: dict[str, Any],
    allowed_refs: list[str] | set[str],
    *,
    offered_case_ids: Collection[str] | None = None,
) -> dict[str, Any]:
    """Returns a verdict; never raises. The caller decides what to do
    with an ungrounded answer (retry, or record it as such).

    `offered_case_ids` is the past cases the model was shown (ADR-011); naming one it was not shown is a
    problem, like citing evidence that does not exist. None means the caller does not check."""
    fabricated = find_hallucinated_citations(diagnosis, allowed_refs)
    unsupported = requires_supporting_evidence(diagnosis)
    missing = find_missing_required_fields(diagnosis)
    unoffered = find_unoffered_cases(diagnosis, offered_case_ids)

    problems = []
    if missing:
        problems.append("omitted required field(s): " + ", ".join(missing))
    if fabricated:
        problems.append(
            "cited evidence reference ids that do not exist: " + ", ".join(fabricated)
        )
    if unsupported:
        problems.append("gave a diagnosis without citing any supporting evidence")
    if unoffered:
        problems.append("named past case ids that were not offered: " + ", ".join(unoffered))

    return {
        "grounded": not problems,
        "unoffered_cases": unoffered,
        "hallucinated_refs": fabricated,
        "unsupported_diagnosis": unsupported,
        "missing_fields": missing,
        "problems": problems,
    }


def correction_message(verdict: dict[str, Any], allowed_refs: list[str] | set[str]) -> str:
    """What to send back when an answer fails the check, so the retry
    has a chance of being different rather than a re-roll."""
    lines = ["Your diagnosis was rejected for the following reason(s):"]
    lines += [f"- You {problem}." for problem in verdict["problems"]]
    lines.append("")
    lines.append("The only citable reference ids are:")
    lines.append(", ".join(sorted(allowed_refs)) or "(none)")
    lines.append("")
    lines.append(
        "Call submit_diagnosis again with every required field filled in, citing only "
        "those ids. If none of them support a diagnosis, abstain -- that is a valid answer."
    )
    return "\n".join(lines)
