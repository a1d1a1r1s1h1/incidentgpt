"""The effective-diagnosis seam (ADR-010): what "the diagnosis" is for one incident, in each mode.

Pure: no database, no model, no clock. One test per row of the ADR-010 state table.
"""
from __future__ import annotations

from typing import Any

import pytest
from incidentgpt import diagnosis

RULES_NAMED = {"decision": "candidate", "top_category": "memory_exhaustion", "top_score": 0.77}
RULES_ABSTAINED = {"decision": "no_diagnosis", "top_category": None, "top_score": 0.1}


def ai_record(**overrides: Any) -> dict[str, Any]:
    record: dict[str, Any] = {
        "schema": 1,
        "status": "diagnosed",
        "category": "cpu_throttling",
        "proposed_cause": None,
        "decision": "select_alternate",
        "rationale": "Throttling is at 90 percent.",
        "confidence": 0.85,
        "grounded": True,
        "supporting_evidence": ["prometheus:cpu"],
        "contradictory_evidence": [],
        "provider": "lovable-gateway",
        "model": "google/gemini-3.8-flash",
        "prompt_version": "1.0",
        "generated_at": "2026-10-26T20:00:00+00:00",
        "duration_seconds": 4.2,
        "fallback_reason": None,
        "similar_cases": [],
        "cases_unavailable": None,
    }
    record.update(overrides)
    return record


def decide(mode: str = "ai", ai: Any = None, correlation: Any = RULES_NAMED, converged: bool = True):
    return diagnosis.effective_diagnosis(mode=mode, ai=ai, correlation=correlation, converged=converged)


# --- the switch -------------------------------------------------------------------------------


def test_mode_defaults_to_rules():
    assert diagnosis.diagnosis_mode({}) == "rules"


@pytest.mark.parametrize("value", ["AI", "ai ", " ai", "on", "1", "", "rules", "shadow"])
def test_mode_ai_only_when_exactly_ai(value):
    assert diagnosis.diagnosis_mode({diagnosis.MODE_ENV: value}) == "rules"
    assert diagnosis.diagnosis_mode({diagnosis.MODE_ENV: "ai"}) == "ai"


# --- rules mode: what exists today -----------------------------------------------------------


def test_rules_mode_no_correlation_is_pending():
    result = decide(mode="rules", correlation=None, converged=False)
    assert (result.state, result.source, result.label, result.category) == (
        "pending", "rules", diagnosis.LABEL_RULES, None
    )


def test_rules_mode_top_category_is_diagnosed_by_rules():
    result = decide(mode="rules")
    assert (result.state, result.source, result.label, result.category) == (
        "diagnosed", "rules", diagnosis.LABEL_RULES, "memory_exhaustion"
    )
    assert result.explanation is None and result.model is None


def test_rules_mode_no_top_category_is_abstained():
    result = decide(mode="rules", correlation=RULES_ABSTAINED)
    assert (result.state, result.source, result.label, result.category) == (
        "abstained", "rules", diagnosis.LABEL_RULES, None
    )


# --- ai mode ----------------------------------------------------------------------------------


def test_ai_mode_unconverged_is_pending_gathering_evidence():
    result = decide(converged=False)
    assert (result.state, result.label, result.category) == (
        "pending", diagnosis.LABEL_PENDING_EVIDENCE, None
    )


def test_ai_mode_converged_without_answer_is_pending_ai_reasoning():
    result = decide(converged=True)
    assert (result.state, result.label, result.category) == (
        "pending", diagnosis.LABEL_PENDING_AI, None
    )


def test_ai_diagnosed_uses_ai_category_not_rules():
    result = decide(ai=ai_record())
    assert (result.state, result.source, result.label, result.category) == (
        "diagnosed", "ai", diagnosis.LABEL_AI, "cpu_throttling"
    )
    assert result.explanation == "Throttling is at 90 percent."
    assert result.confidence == 0.85
    assert result.grounded is True
    assert result.model == "lovable-gateway:google/gemini-3.8-flash"
    assert result.generated_at == "2026-10-26T20:00:00+00:00"


def test_ai_abstained_stays_abstained_even_if_rules_named_a_cause():
    record = ai_record(status="abstained", category=None, decision="abstain")
    result = decide(ai=record)
    assert (result.state, result.source, result.label, result.category) == (
        "abstained", "ai", diagnosis.LABEL_AI_ABSTAINED, None
    )


def test_ai_proposed_has_no_plannable_category():
    record = ai_record(status="proposed", category=None, proposed_cause="dns_failure", decision="propose_new")
    result = decide(ai=record)
    assert (result.state, result.source, result.label) == ("proposed", "ai", diagnosis.LABEL_AI_PROPOSES)
    assert result.category is None
    assert result.proposed_cause == "dns_failure"


def test_ai_record_carries_case_provenance():
    record = ai_record(similar_cases=["a:1"], cases_unavailable="recall failed: boom")
    result = decide(ai=record)
    assert result.similar_cases == ("a:1",)
    assert result.cases_unavailable == "recall failed: boom"


def test_ai_record_carries_what_the_memory_offered():
    cases = {"offered": ["a:1"], "unavailable": None, "as_of": "2026-10-26T19:00:00+00:00", "available": 8}
    assert decide(ai=ai_record(cases=cases)).cases == cases
    assert decide(ai=ai_record()).cases is None  # a record from before the memory has no such section
    assert decide(ai=ai_record(cases="not a mapping")).cases is None


# --- fallbacks --------------------------------------------------------------------------------


def fallback(reason: str, category: str | None = "memory_exhaustion") -> dict[str, Any]:
    return ai_record(status="fallback", category=category, fallback_reason=reason, grounded=False)


def test_fallback_timeout_is_rules_unavailable():
    result = decide(ai=fallback("timeout"))
    assert (result.state, result.source, result.label, result.category) == (
        "diagnosed", "rules", diagnosis.LABEL_FALLBACK_UNAVAILABLE, "memory_exhaustion"
    )
    assert result.fallback_reason == "timeout"
    assert result.explanation is None


def test_fallback_ai_failed_is_rules_unavailable():
    result = decide(ai=fallback("ai_failed"))
    assert (result.label, result.fallback_reason) == (diagnosis.LABEL_FALLBACK_UNAVAILABLE, "ai_failed")


def test_fallback_ungrounded_is_rules_ungrounded_label():
    result = decide(ai=fallback("ungrounded"))
    assert (result.source, result.label, result.fallback_reason) == (
        "rules", diagnosis.LABEL_FALLBACK_UNGROUNDED, "ungrounded"
    )


def test_fallback_not_run_says_the_ai_did_not_run():
    # History from before the AI was switched on: never "still reasoning", never "unavailable".
    result = decide(ai=fallback("not_run"))
    assert (result.source, result.label, result.fallback_reason, result.category) == (
        "rules", diagnosis.LABEL_FALLBACK_NOT_RUN, "not_run", "memory_exhaustion"
    )
    assert diagnosis.LABEL_FALLBACK_NOT_RUN == "rules (AI did not run)"


def test_fallback_with_rules_abstained_is_abstained():
    result = decide(ai=fallback("timeout", category=None), correlation=RULES_ABSTAINED)
    assert (result.state, result.source, result.category) == ("abstained", "rules", None)


def test_ai_record_present_is_honoured_in_rules_mode():
    # The kill switch (mode back to rules) must not rewrite what the AI already decided.
    result = decide(mode="rules", ai=ai_record())
    assert (result.source, result.label, result.category) == ("ai", diagnosis.LABEL_AI, "cpu_throttling")


@pytest.mark.parametrize("record", [{"status": "bogus"}, {}, "oops", {"status": "diagnosed", "category": None}])
def test_unreadable_ai_record_falls_back_to_rules_label(record):
    result = decide(ai=record)
    assert (result.state, result.source, result.label, result.category) == (
        "diagnosed", "rules", diagnosis.LABEL_FALLBACK_UNAVAILABLE, "memory_exhaustion"
    )
    assert result.fallback_reason == "ai_failed"


# --- reading an incident or a list row --------------------------------------------------------


def test_from_incident_reads_the_three_columns(monkeypatch):
    monkeypatch.setenv(diagnosis.MODE_ENV, "ai")
    incident = {"diagnosis": ai_record(), "correlation_result": RULES_NAMED, "enrichment_ticks": 4}
    result = diagnosis.from_incident(incident)
    assert (result.source, result.category) == ("ai", "cpu_throttling")


def test_from_incident_converged_means_four_ticks():
    waiting = diagnosis.from_incident(
        {"diagnosis": None, "correlation_result": RULES_NAMED, "enrichment_ticks": 3}, mode="ai"
    )
    reasoning = diagnosis.from_incident(
        {"diagnosis": None, "correlation_result": RULES_NAMED, "enrichment_ticks": 4}, mode="ai"
    )
    assert waiting.label == diagnosis.LABEL_PENDING_EVIDENCE
    assert reasoning.label == diagnosis.LABEL_PENDING_AI


def test_from_row_matches_from_incident():
    incident = {"diagnosis": ai_record(), "correlation_result": RULES_NAMED, "enrichment_ticks": 4}
    row = {
        "ai_diagnosis": ai_record(),
        "rules_category": "memory_exhaustion",
        "decision": "candidate",
        "enrichment_ticks": 4,
    }
    assert diagnosis.from_row(row, mode="ai") == diagnosis.from_incident(incident, mode="ai")


def test_from_row_falls_back_to_the_diagnosis_alias_when_rules_category_is_absent():
    # Rows from before the raw columns existed carry only the `diagnosis` alias (the rules' category).
    row = {"diagnosis": "memory_exhaustion", "decision": "candidate", "enrichment_ticks": 4}
    assert diagnosis.from_row(row, mode="rules").category == "memory_exhaustion"


def test_from_row_without_a_decision_has_no_rules_conclusion():
    row = {"ai_diagnosis": None, "rules_category": None, "decision": None, "enrichment_ticks": 1}
    assert diagnosis.from_row(row, mode="rules").state == "pending"


# --- scoring ----------------------------------------------------------------------------------


def test_prediction_of_each_state():
    assert diagnosis.prediction_of(decide(ai=ai_record())) == {
        "decision": "candidate",
        "top_category": "cpu_throttling",
    }
    proposed = ai_record(status="proposed", category=None, proposed_cause="dns_failure")
    assert diagnosis.prediction_of(decide(ai=proposed)) == {
        "decision": "candidate",
        "top_category": "dns_failure",
    }
    abstained = ai_record(status="abstained", category=None)
    assert diagnosis.prediction_of(decide(ai=abstained)) == {
        "decision": "no_diagnosis",
        "top_category": None,
    }
    assert diagnosis.prediction_of(decide()) == {"decision": "no_diagnosis", "top_category": None}


# --- why there is no AI run to show ------------------------------------------------------------
#
# The retrieval and LLM stages and the console's confidence line used to say "not enabled" for any incident
# with no AI run, which stopped being true in `ai` mode. They now say why, in words the backend itself
# recorded. In rules mode the AI really is not enabled, and there is nothing more to say.


@pytest.mark.parametrize(
    "reason, text",
    [
        ("not_run", "the AI did not run for this incident"),
        ("timeout", "the AI did not answer in time"),
        ("ai_failed", "the AI call failed"),
        ("ungrounded", "the AI's answer was not used"),
    ],
)
def test_no_run_says_why_for_each_fallback(reason, text):
    assert diagnosis.no_run(decide(ai=fallback(reason))) == ("unavailable", text)


def test_no_run_says_the_ai_is_working_in_its_own_words():
    assert diagnosis.no_run(decide(converged=True)) == ("pending", diagnosis.LABEL_PENDING_AI)
    assert diagnosis.no_run(decide(converged=False)) == ("pending", diagnosis.LABEL_PENDING_EVIDENCE)


@pytest.mark.parametrize("correlation", [RULES_NAMED, RULES_ABSTAINED, None])
def test_no_run_says_nothing_in_rules_mode_where_the_ai_is_simply_not_enabled(correlation):
    assert diagnosis.no_run(decide(mode="rules", correlation=correlation)) is None


def test_no_run_says_nothing_for_an_incident_the_ai_answered():
    assert diagnosis.no_run(decide(ai=ai_record())) is None
    assert diagnosis.no_run(decide(ai=ai_record(status="abstained", category=None))) is None


def _note(eff):
    return diagnosis.confidence_note(eff.state, eff.source, eff.label)


@pytest.mark.parametrize(
    "eff, text",
    [
        (decide(ai=fallback("not_run")), "rules (AI did not run)"),
        (decide(ai=fallback("timeout")), "rules (AI unavailable)"),
        (decide(converged=True), "the AI is reasoning"),
        (decide(converged=False), "gathering evidence"),
        (decide(ai=ai_record(status="abstained", category=None)), "AI abstained"),
        (decide(ai=ai_record(confidence=None)), "confidence not reported"),
    ],
)
def test_confidence_note_says_why_there_is_no_number_in_the_diagnosis_own_words(eff, text):
    assert _note(eff) == text


def test_confidence_note_is_silent_in_rules_mode_and_for_unreadable_input():
    assert _note(decide(mode="rules")) is None
    assert diagnosis.confidence_note(None, None, None) is None
    assert diagnosis.confidence_note("diagnosed", "rules", "") is None
