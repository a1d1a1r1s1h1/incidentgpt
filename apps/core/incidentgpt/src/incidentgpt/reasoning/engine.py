"""Reasoning Engine: bounded, evidence-grounded diagnosis.

The model's autonomy here is deliberately narrow. It cannot query the
telemetry stores; it can only ask for specific reference ids that were
already handed to it, a capped number of times. It cannot propose a
remediation. And its citations are checked against the incident's real
evidence before the answer is accepted -- an answer citing an id that
does not exist is sent back once with the reason, and recorded as
ungrounded if it fails again.

That last part is why grounding is reported rather than enforced by
discarding: a diagnosis that failed the check is a fact about the
system worth measuring, not something to hide by retrying until it
passes.
"""
from __future__ import annotations

import logging
from typing import Any, Callable

from incidentgpt.reasoning import guardrails, prompt, schemas
from incidentgpt.reasoning.provider import LLMProvider, ProviderResponse

logger = logging.getLogger(__name__)

# 1.1: the AI may read bounded log excerpts (ADR-012). Recorded on every diagnosis, and frozen with an evaluation.
REASONING_PROMPT_VERSION = "1.1"
MAX_EVIDENCE_CALLS = 4
MAX_TURNS = 8

EvidenceResolver = Callable[[str], str]


def _abstention(reason: str, **extra: Any) -> dict[str, Any]:
    return {
        "decision": "abstain",
        "selected_hypothesis": None,
        "alternative_hypothesis": None,
        "supporting_evidence": [],
        "contradictory_evidence": [],
        "reasoning_confidence": 0.0,
        "needs_more_data": True,
        "rationale": reason,
        **extra,
    }


def _assistant_content(response: ProviderResponse) -> Any:
    """Echo the provider's own blocks when it gave us them; otherwise
    reconstruct an equivalent turn (the test double has no raw form)."""
    if response.raw is not None and getattr(response.raw, "content", None) is not None:
        return response.raw.content

    blocks: list[dict[str, Any]] = []
    if response.text:
        blocks.append({"type": "text", "text": response.text})
    for call in response.tool_calls:
        blocks.append(
            {"type": "tool_use", "id": call.id, "name": call.name, "input": call.arguments}
        )
    return blocks


class ReasoningEngine:
    def __init__(
        self,
        provider: LLMProvider,
        evidence_resolver: EvidenceResolver | None = None,
        knowledge_index: Any = None,
        max_evidence_calls: int = MAX_EVIDENCE_CALLS,
        max_turns: int = MAX_TURNS,
    ) -> None:
        self.provider = provider
        self.evidence_resolver = evidence_resolver
        self.knowledge_index = knowledge_index
        self.max_evidence_calls = max_evidence_calls
        self.max_turns = max_turns

    def _resolve_evidence(self, ref: str, allowed_refs: list[str]) -> str:
        if ref not in allowed_refs:
            # Refusing an unlisted ref keeps the drill-down inside this
            # incident's own evidence rather than the whole store.
            return f"'{ref}' is not one of this incident's evidence reference ids."
        if self.evidence_resolver is None:
            return f"No raw payload is available for '{ref}'."
        try:
            return self.evidence_resolver(ref)
        except Exception:
            logger.exception("evidence resolution failed for %s", ref)
            return f"Could not retrieve '{ref}'."

    def _retrieve(
        self,
        evidence_summary: dict[str, Any] | None,
        correlation_result: dict[str, Any] | None,
    ) -> tuple[str | None, dict[str, Any]]:
        """Retrieval failing degrades the turn to rules+LLM rather than
        failing it -- the reasoning stage does not depend on the corpus
        being reachable."""
        if self.knowledge_index is None:
            return None, {"enabled": False}
        try:
            from incidentgpt.rag import retrieval as rag_retrieval

            categories = rag_retrieval.leading_categories(correlation_result)
            query = rag_retrieval.build_query(evidence_summary, correlation_result)
            results = self.knowledge_index.retrieve(query, categories=categories)
            return rag_retrieval.format_for_prompt(results), {
                "enabled": True,
                "categories": categories,
                "chunk_ids": [item.chunk.chunk_id for item in results],
                "knowledge_versions": sorted(
                    {item.chunk.knowledge_version for item in results if item.chunk.knowledge_version}
                ),
            }
        except Exception:
            logger.exception("knowledge retrieval failed")
            return None, {"enabled": True, "error": True}

    def reason(
        self,
        scope: dict[str, Any] | None,
        evidence_summary: dict[str, Any] | None,
        correlation_result: dict[str, Any] | None,
        case_context: prompt.CaseContext | None = None,
    ) -> dict[str, Any]:
        allowed_refs = prompt.collect_evidence_refs(evidence_summary)
        retrieved_knowledge, retrieval_provenance = self._retrieve(
            evidence_summary, correlation_result
        )
        # The past cases this model is shown (ADR-011): the guardrail checks `similar_cases` against exactly
        # these, and the result records them, so it is attributable to what it was given.
        offered_cases = tuple(case_context.case_ids) if case_context is not None else ()
        messages: list[dict[str, Any]] = [
            {
                "role": "user",
                "content": prompt.build_user_message(
                    scope, evidence_summary, correlation_result, retrieved_knowledge, case_context
                ),
            }
        ]

        evidence_calls = 0
        retried_after_rejection = False
        provenance = {
            "provider": {"name": self.provider.name, "model": self.provider.model},
            "prompt_version": REASONING_PROMPT_VERSION,
            "retrieval": retrieval_provenance,
            "cases": {
                "offered": list(offered_cases),
                "unavailable": case_context.unavailable if case_context is not None else None,
                "as_of": case_context.as_of if case_context is not None else None,
                "available": case_context.available if case_context is not None else 0,
            },
        }

        for _turn in range(self.max_turns):
            response = self.provider.complete(prompt.SYSTEM_PROMPT, messages, schemas.TOOLS)
            messages.append({"role": "assistant", "content": _assistant_content(response)})

            submissions = [c for c in response.tool_calls if c.name == "submit_diagnosis"]
            lookups = [c for c in response.tool_calls if c.name == "get_evidence"]

            if submissions:
                diagnosis = dict(submissions[0].arguments)
                verdict = guardrails.validate(diagnosis, allowed_refs, offered_case_ids=offered_cases)

                if not verdict["grounded"] and not retried_after_rejection:
                    retried_after_rejection = True
                    messages.append(
                        {
                            "role": "user",
                            "content": [
                                {
                                    "type": "tool_result",
                                    "tool_use_id": submissions[0].id,
                                    "content": guardrails.correction_message(
                                        verdict, allowed_refs
                                    ),
                                    "is_error": True,
                                }
                            ],
                        }
                    )
                    continue

                diagnosis["grounding"] = verdict
                diagnosis["evidence_calls"] = evidence_calls
                diagnosis.update(provenance)
                return diagnosis

            if lookups:
                results = []
                for call in lookups:
                    if evidence_calls >= self.max_evidence_calls:
                        body = (
                            "Evidence drill-down budget is exhausted. Decide with what "
                            "you have, or abstain."
                        )
                    else:
                        evidence_calls += 1
                        body = self._resolve_evidence(
                            str(call.arguments.get("evidence_ref", "")), allowed_refs
                        )
                    results.append(
                        {"type": "tool_result", "tool_use_id": call.id, "content": body}
                    )
                # All results go back in one user message; splitting them
                # trains the model out of asking for several at once.
                messages.append({"role": "user", "content": results})
                continue

            # No tool call: ask once for the missing submission, then stop.
            if retried_after_rejection:
                break
            retried_after_rejection = True
            messages.append(
                {"role": "user", "content": "Call submit_diagnosis now with your decision."}
            )

        return _abstention(
            "The reasoning turn ended without a grounded diagnosis.",
            grounding={
                "grounded": False,
                "hallucinated_refs": [],
                "unsupported_diagnosis": True,
                "problems": ["no diagnosis was submitted"],
            },
            evidence_calls=evidence_calls,
            **provenance,
        )
