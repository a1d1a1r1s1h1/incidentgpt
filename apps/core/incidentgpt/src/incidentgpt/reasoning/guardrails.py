"""Grounding checks applied to the model's answer.

These run outside the model. A prompt instruction not to invent
reference ids is a request; this is the check. Every cited id must
exist in the incident's real evidence, and a diagnosis citing an id
that was never supplied is treated as ungrounded rather than
accepted -- otherwise a fabricated citation reads exactly like a real
one downstream.
"""
from __future__ import annotations

from typing import Any

CITATION_FIELDS = ("supporting_evidence", "contradictory_evidence")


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


def requires_supporting_evidence(diagnosis: dict[str, Any]) -> bool:
    """A non-abstaining diagnosis has to point at something.

    Abstention is exempt: declining precisely because there is nothing
    to cite is the honest case, not an ungrounded one.
    """
    if diagnosis.get("decision") == "abstain":
        return False
    return not (diagnosis.get("supporting_evidence") or [])


def validate(diagnosis: dict[str, Any], allowed_refs: list[str] | set[str]) -> dict[str, Any]:
    """Returns a verdict; never raises. The caller decides what to do
    with an ungrounded answer (retry, or record it as such)."""
    fabricated = find_hallucinated_citations(diagnosis, allowed_refs)
    unsupported = requires_supporting_evidence(diagnosis)

    problems = []
    if fabricated:
        problems.append(
            "cited evidence reference ids that do not exist: " + ", ".join(fabricated)
        )
    if unsupported:
        problems.append("gave a diagnosis without citing any supporting evidence")

    return {
        "grounded": not problems,
        "hallucinated_refs": fabricated,
        "unsupported_diagnosis": unsupported,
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
        "Call submit_diagnosis again, citing only those ids. If none of them support "
        "a diagnosis, abstain -- that is a valid answer."
    )
    return "\n".join(lines)
