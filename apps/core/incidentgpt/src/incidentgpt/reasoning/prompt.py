"""Builds the reasoning turn's input.

The model receives the structured evidence summary and the ranked
hypotheses -- never a raw log dump. Raw payloads stay behind
get_evidence, so the context is bounded and every claim the model
makes has a reference id it could have cited.

Anti-anchoring is handled here in wording, and it is a real limitation
rather than a solved problem: presenting ranked hypotheses invites
agreement with the top one, so the prompt states plainly that the
ranking is a scoring function rather than a verdict, that disagreeing
is a valid and useful outcome, and it requires contradictory evidence
in every answer. LLMs still show measurable order bias under explicit
instruction not to; that is why hypothesis-order sensitivity is a
planned ablation rather than something these sentences claim to fix.
"""
from __future__ import annotations

import json
from typing import Any

SYSTEM_PROMPT = """You are the reasoning stage of an automated Kubernetes incident \
diagnosis system.

Upstream of you, a deterministic correlation engine scored a set of root-cause \
hypotheses from telemetry evidence. Those scores are an unnormalized weighted sum \
of rule signals -- a scoring function, not a calibrated probability and not a \
verdict. Your job is to weigh the evidence yourself and decide.

You have four available outcomes, and they are all legitimate:
- confirm_candidate: the top-ranked hypothesis is the best explanation.
- select_alternate: a different supplied hypothesis explains the evidence better.
- propose_new: none of the supplied hypotheses fit; the evidence points elsewhere. \
This requires stronger evidence than picking a supplied one, because the rules that \
produced the list did not anticipate it.
- abstain: the evidence does not yet support any diagnosis. Abstaining on thin \
evidence is correct behaviour, not a failure.

Rules you must follow:
1. Cite evidence only by the reference ids given to you. Never invent a reference \
id. If you cannot support a claim with a supplied id, do not make the claim.
2. Always fill in contradictory_evidence: what in the evidence argues against your \
diagnosis, or what you would expect to see if you were wrong. An empty list asserts \
that nothing contradicts it.
3. Do not propose remediation, commands, or fixes. Diagnosis only -- a separate \
stage decides what to do about it.
4. reasoning_confidence is your own estimate. Do not inflate it to match the \
correlation score.

You may also be given retrieved operational knowledge: runbook sections for the candidate categories, plus a couple retrieved without regard to category so a wrong hypothesis cannot hide the relevant one. Treat it as reference material, not as evidence about this incident and not as ground truth. It describes what a category usually looks like, and this incident may not match. Never cite a runbook as though it were an observation, and never let it override what the evidence shows.

If the evidence summary is not enough, call get_evidence on a specific reference id \
before deciding. Then call submit_diagnosis exactly once."""


def _format_feature(name: str, feature: dict[str, Any]) -> str:
    value = feature.get("value")
    refs = feature.get("evidence_refs") or []
    detail = feature.get("detail")
    line = f"- {name}: {value}"
    if detail:
        line += f"  (detail: {json.dumps(detail, default=str)})"
    if refs:
        line += f"  [refs: {', '.join(refs)}]"
    return line


def collect_evidence_refs(evidence_summary: dict[str, Any] | None) -> list[str]:
    """Every reference id the model is allowed to cite."""
    refs: list[str] = []
    for feature in (evidence_summary or {}).values():
        for ref in (feature or {}).get("evidence_refs") or []:
            if ref not in refs:
                refs.append(ref)
    return refs


def build_user_message(
    scope: dict[str, Any] | None,
    evidence_summary: dict[str, Any] | None,
    correlation_result: dict[str, Any] | None,
    retrieved_knowledge: str | None = None,
) -> str:
    scope = scope or {}
    evidence_summary = evidence_summary or {}
    correlation = correlation_result or {}

    sections = ["## Incident scope", ""]
    sections.append(f"- namespace: {scope.get('namespace')}")
    sections.append(f"- pod: {scope.get('pod')}")
    sections.append(f"- deployment: {scope.get('deployment')}")
    sections.append(f"- node: {scope.get('node')}")
    sections.append(f"- services: {', '.join(scope.get('services') or []) or 'unknown'}")
    sections.append(
        f"- upstream callers: {', '.join(scope.get('upstream_services') or []) or 'none observed'}"
    )
    sections.append(
        f"- downstream dependencies: {', '.join(scope.get('downstream_services') or []) or 'none observed'}"
    )

    sections += ["", "## Evidence summary", ""]
    if evidence_summary:
        for name, feature in sorted(evidence_summary.items()):
            sections.append(_format_feature(name, feature or {}))
    else:
        sections.append("(no evidence extracted)")

    sections += ["", "## Ranked hypotheses from the correlation engine", ""]
    hypotheses = correlation.get("hypotheses") or []
    if hypotheses:
        for hypothesis in hypotheses:
            signals = ", ".join(
                signal["name"] for signal in hypothesis.get("signals") or []
            ) or "no signals fired"
            sections.append(
                f"- {hypothesis.get('category')}: hypothesis_score="
                f"{hypothesis.get('hypothesis_score')} (signals: {signals})"
            )
        sections.append("")
        sections.append(
            f"The engine's own decision was '{correlation.get('decision')}' "
            f"against an abstention threshold of {correlation.get('abstain_threshold')}."
        )
    else:
        sections.append("(the correlation engine produced no hypotheses)")

    if retrieved_knowledge:
        sections += ["", "## Retrieved operational knowledge (reference, not evidence)", ""]
        sections.append(retrieved_knowledge)

    refs = collect_evidence_refs(evidence_summary)
    sections += ["", "## Citable evidence reference ids", ""]
    sections.append(", ".join(refs) if refs else "(none)")

    return "\n".join(sections)
