"""The records the AI-diagnosis worker and the settle sweep write into `incidents.diagnosis` (ADR-010).

Pure builders: a model's answer in, the stored record out. The rule they enforce is the one the ADR is built
on: only a grounded answer becomes the diagnosis; an answer that fails the check, or never arrived, becomes a
labelled fallback to the rules, and an abstention stays an abstention.
"""
from __future__ import annotations

import datetime
from typing import Any

import pytest
from incidentgpt.reasoning import records

NOW = datetime.datetime(2026, 10, 26, 20, 0, tzinfo=datetime.UTC)
SCOPE = {"namespace": "demo", "pod": "payment-abc", "deployment": "payment"}


def payload(**result: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "decision": "confirm_candidate",
        "selected_hypothesis": "memory_exhaustion",
        "alternative_hypothesis": "cpu_throttling",
        "supporting_evidence": ["k8s_resource_event:1"],
        "contradictory_evidence": [],
        "reasoning_confidence": 0.9,
        "needs_more_data": False,
        "rationale": "Five OOM kills on the payment container.",
        "grounding": {"grounded": True, "problems": []},
        "provider": {"name": "lovable-gateway", "model": "google/gemini-3.8-flash"},
        "prompt_version": "1.0",
    }
    body.update(result)
    return {"mode": "ai", "generated_at": NOW.isoformat(), "duration_seconds": 4.2, "result": body}


# --- a model's answer ------------------------------------------------------------------------------


def test_a_grounded_confirmation_is_a_diagnosis():
    record = records.diagnosis_record(payload(), rules_category="memory_exhaustion")
    assert (record["schema"], record["status"], record["category"]) == (1, "diagnosed", "memory_exhaustion")
    assert record["decision"] == "confirm_candidate"
    assert record["confidence"] == 0.9 and record["grounded"] is True
    assert (record["provider"], record["model"]) == ("lovable-gateway", "google/gemini-3.8-flash")
    assert record["supporting_evidence"] == ["k8s_resource_event:1"]
    assert record["generated_at"] == NOW.isoformat() and record["duration_seconds"] == 4.2
    assert record["fallback_reason"] is None and record["proposed_cause"] is None


def test_a_selected_alternate_is_the_ais_category_not_the_rules():
    record = records.diagnosis_record(
        payload(decision="select_alternate", selected_hypothesis="cpu_throttling"),
        rules_category="memory_exhaustion",
    )
    assert (record["status"], record["category"]) == ("diagnosed", "cpu_throttling")


def test_a_proposed_cause_is_not_a_category():
    record = records.diagnosis_record(
        payload(decision="propose_new", selected_hypothesis="dns_failure"), rules_category="memory_exhaustion"
    )
    assert (record["status"], record["category"], record["proposed_cause"]) == ("proposed", None, "dns_failure")


def test_an_abstention_is_an_abstention_not_a_fallback():
    record = records.diagnosis_record(
        payload(decision="abstain", selected_hypothesis=None, supporting_evidence=[]),
        rules_category="memory_exhaustion",
    )
    assert (record["status"], record["category"], record["fallback_reason"]) == ("abstained", None, None)


def test_an_ungrounded_answer_falls_back_to_the_rules():
    ungrounded = {"grounded": False, "problems": ["cited evidence reference ids that do not exist: x"]}
    record = records.diagnosis_record(payload(grounding=ungrounded), rules_category="memory_exhaustion")
    assert (record["status"], record["fallback_reason"], record["category"]) == (
        "fallback", "ungrounded", "memory_exhaustion"
    )
    assert record["grounded"] is False


def test_no_answer_at_all_is_a_failure_not_an_ungrounded_answer():
    # The engine's own "the turn ended without a diagnosis" abstention is not the AI abstaining.
    nothing = {"grounded": False, "problems": ["no diagnosis was submitted"]}
    record = records.diagnosis_record(
        payload(decision="abstain", selected_hypothesis=None, grounding=nothing), rules_category="memory_exhaustion"
    )
    assert (record["status"], record["fallback_reason"]) == ("fallback", "ai_failed")


def test_a_confirmation_that_names_no_category_is_ungrounded():
    record = records.diagnosis_record(payload(selected_hypothesis=None), rules_category="memory_exhaustion")
    assert (record["status"], record["fallback_reason"]) == ("fallback", "ungrounded")


def test_the_rationale_is_capped():
    record = records.diagnosis_record(payload(rationale="x" * 5000), rules_category=None)
    assert len(record["rationale"]) == records.MAX_RATIONALE == 2000


def test_case_provenance_is_copied_from_the_result():
    cases = {"offered": ["a:1"], "unavailable": "recall failed: boom", "as_of": NOW.isoformat(), "available": 3}
    record = records.diagnosis_record(payload(similar_cases=["a:1"], cases=cases), rules_category=None)
    assert record["similar_cases"] == ["a:1"]
    assert record["cases"] == cases
    assert record["cases_unavailable"] == "recall failed: boom"


# --- fallbacks -------------------------------------------------------------------------------------


@pytest.mark.parametrize("reason", ["ai_failed", "timeout", "not_run"])
def test_a_fallback_record_carries_the_rules_category_and_why(reason):
    record = records.fallback_record(reason, rules_category="memory_exhaustion", now=NOW)
    assert (record["status"], record["fallback_reason"], record["category"]) == (
        "fallback", reason, "memory_exhaustion"
    )
    assert record["generated_at"] == NOW.isoformat()
    assert record["rationale"] == "" and record["confidence"] is None and record["model"] is None


# --- the plan --------------------------------------------------------------------------------------


def test_the_plan_comes_from_the_records_category():
    record = records.diagnosis_record(
        payload(decision="select_alternate", selected_hypothesis="cpu_throttling"),
        rules_category="memory_exhaustion",
    )
    assert records.plan_for(record, SCOPE, {})["action"] == "scale_replicas"


def test_a_fallback_plans_from_the_rules_category():
    record = records.fallback_record("timeout", rules_category="memory_exhaustion", now=NOW)
    assert records.plan_for(record, SCOPE, {})["action"] == "restart_pod"


def test_no_category_means_no_plan():
    abstained = records.diagnosis_record(
        payload(decision="abstain", selected_hypothesis=None, supporting_evidence=[]), rules_category="memory_exhaustion"
    )
    proposed = records.diagnosis_record(
        payload(decision="propose_new", selected_hypothesis="dns_failure"), rules_category=None
    )
    no_rules = records.fallback_record("not_run", rules_category=None, now=NOW)
    for record in (abstained, proposed, no_rules):
        assert records.plan_for(record, SCOPE, {})["action"] is None
