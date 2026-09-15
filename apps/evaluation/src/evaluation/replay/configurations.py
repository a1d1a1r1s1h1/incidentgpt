"""The ablation comparison's pipeline configurations, as real callables
against a frozen snapshot -- not six separate reimplementations, but
one shared call into the live pipeline's own `correlation.engine` and
`reasoning.engine.ReasoningEngine`, varying only which optional inputs
each configuration is allowed to see. That is what keeps the
comparison honest: every configuration receives the same structured
`evidence_summary`, and the only thing that differs between rows is
exactly what the design spec's table says differs.

    rules_only  evidence_summary                              -> rules
    llm_only    evidence_summary                               -> LLM (no hypotheses, no RAG)
    llm_rag     evidence_summary + retrieved knowledge          -> LLM (no hypotheses)
    rules_llm   evidence_summary + ranked hypotheses            -> LLM (no RAG)
    full        evidence_summary + ranked hypotheses + RAG      -> LLM
    ml_llm      evidence_summary + ML-ranked hypotheses + RAG   -> LLM (Phase 14+, not built)

Every configuration returns the same correlation_result-shaped dict
(`decision`, `top_category`) so `scoring.trial.score_trial` can score
any of them without caring which one produced it -- comparability by
construction, not by convention every caller has to remember.

The four LLM-based rows never call a real model on their own
initiative. Each takes an optional `reasoning_engine`; when it is
None (the default, and the only state possible until credentials are
supplied and spend is approved), the configuration returns an explicit
"not run" result rather than either fabricating a diagnosis or
silently skipping -- the same fail-closed posture the Policy Engine
and Verification already take elsewhere in this project.
"""
from __future__ import annotations

from typing import Any

from incidentgpt.correlation import engine as correlation_engine

RULES_ONLY = "rules_only"
LLM_ONLY = "llm_only"
LLM_RAG = "llm_rag"
RULES_LLM = "rules_llm"
FULL = "full"
ML_LLM = "ml_llm"

CONFIGURATIONS = (RULES_ONLY, LLM_ONLY, LLM_RAG, RULES_LLM, FULL, ML_LLM)


def _not_run(reason: str) -> dict[str, Any]:
    return {
        "correlation_result": {"decision": "no_diagnosis", "top_category": None},
        "not_run": True,
        "reason": reason,
    }


def _from_diagnosis(diagnosis: dict[str, Any]) -> dict[str, Any]:
    """Adapts the Reasoning Engine's four-outcome contract
    (confirm_candidate / select_alternate / propose_new / abstain)
    into the same {decision, top_category} shape correlation.engine
    already produces, so scoring never has to know which configuration
    it is looking at."""
    if diagnosis.get("decision") == "abstain":
        correlation_result = {"decision": "no_diagnosis", "top_category": None}
    else:
        correlation_result = {
            "decision": "candidate",
            "top_category": diagnosis.get("selected_hypothesis"),
        }
    return {
        "correlation_result": correlation_result,
        "not_run": False,
        "diagnosis": diagnosis,
    }


def run_rules_only(evidence_summary: dict[str, Any]) -> dict[str, Any]:
    result = correlation_engine.correlate(evidence_summary)
    return {"correlation_result": result, "not_run": False, "diagnosis": None}


def run_llm_only(
    scope: dict[str, Any], evidence_summary: dict[str, Any], reasoning_engine: Any | None
) -> dict[str, Any]:
    if reasoning_engine is None:
        return _not_run("llm_only requires an LLM provider; none was supplied")
    diagnosis = reasoning_engine.reason(scope, evidence_summary, correlation_result=None)
    return _from_diagnosis(diagnosis)


def run_llm_rag(
    scope: dict[str, Any], evidence_summary: dict[str, Any], reasoning_engine: Any | None
) -> dict[str, Any]:
    """Identical to run_llm_only except for what `reasoning_engine` was
    constructed with (a knowledge_index or not) -- retrieval is the
    Reasoning Engine's own concern, not this module's, so the only
    difference here is which engine instance the caller hands in."""
    if reasoning_engine is None:
        return _not_run("llm_rag requires an LLM provider; none was supplied")
    diagnosis = reasoning_engine.reason(scope, evidence_summary, correlation_result=None)
    return _from_diagnosis(diagnosis)


def run_rules_llm(
    scope: dict[str, Any], evidence_summary: dict[str, Any], reasoning_engine: Any | None
) -> dict[str, Any]:
    if reasoning_engine is None:
        return _not_run("rules_llm requires an LLM provider; none was supplied")
    correlation_result = correlation_engine.correlate(evidence_summary)
    diagnosis = reasoning_engine.reason(scope, evidence_summary, correlation_result)
    return _from_diagnosis(diagnosis)


def run_full(
    scope: dict[str, Any], evidence_summary: dict[str, Any], reasoning_engine: Any | None
) -> dict[str, Any]:
    if reasoning_engine is None:
        return _not_run("full requires an LLM provider; none was supplied")
    correlation_result = correlation_engine.correlate(evidence_summary)
    diagnosis = reasoning_engine.reason(scope, evidence_summary, correlation_result)
    return _from_diagnosis(diagnosis)


def run_ml_llm(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
    """Phase 14 (learned correlation) has not been built -- there is no
    ML-ranked-hypotheses input for this row to supply, and inventing
    one would not be an ablation, it would be a fabricated result."""
    return _not_run("ml_llm is not implemented (Phase 14: learned correlation)")


def run(
    configuration: str,
    scope: dict[str, Any],
    evidence_summary: dict[str, Any],
    *,
    reasoning_engine: Any | None = None,
) -> dict[str, Any]:
    if configuration == RULES_ONLY:
        return run_rules_only(evidence_summary)
    if configuration == LLM_ONLY:
        return run_llm_only(scope, evidence_summary, reasoning_engine)
    if configuration == LLM_RAG:
        return run_llm_rag(scope, evidence_summary, reasoning_engine)
    if configuration == RULES_LLM:
        return run_rules_llm(scope, evidence_summary, reasoning_engine)
    if configuration == FULL:
        return run_full(scope, evidence_summary, reasoning_engine)
    if configuration == ML_LLM:
        return run_ml_llm()
    raise ValueError(f"unknown pipeline configuration: {configuration!r}")
