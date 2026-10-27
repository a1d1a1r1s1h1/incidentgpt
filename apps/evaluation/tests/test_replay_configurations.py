"""Specifies the ablation comparison's pipeline configurations.

Every configuration returns the same {decision, top_category} shape
regardless of what produced it, and every LLM-based configuration
refuses to run rather than fabricate a result when no provider was
supplied -- these are the two properties the whole comparison's
validity rests on.
"""
from __future__ import annotations

from incidentgpt.reasoning.provider import FakeProvider, ProviderResponse, ToolCall
from incidentgpt.reasoning.engine import ReasoningEngine
from incidentgpt.reasoning.prompt import CaseContext

from evaluation.replay import configurations

SCOPE = {"namespace": "demo", "deployment": "payment"}
MEMORY_SUMMARY = {
    "oom_killed_count": {"value": 5, "evidence_refs": ["k8s_resource_event:1"]},
    "memory_peak_ratio": {"value": 0.98, "evidence_refs": ["prometheus:memory_ratio"]},
}


def _submit(**overrides):
    arguments = {
        "decision": "confirm_candidate",
        "selected_hypothesis": "memory_exhaustion",
        "alternative_hypothesis": None,
        "supporting_evidence": ["k8s_resource_event:1"],
        "contradictory_evidence": [],
        "reasoning_confidence": 0.9,
        "needs_more_data": False,
        "rationale": "Five OOM kills.",
    }
    arguments.update(overrides)
    return ProviderResponse(
        tool_calls=[ToolCall(id="t1", name="submit_diagnosis", arguments=arguments)]
    )


# --- rules_only -----------------------------------------------------

def test_rules_only_runs_the_real_correlation_engine():
    outcome = configurations.run(configurations.RULES_ONLY, SCOPE, MEMORY_SUMMARY)
    assert outcome["not_run"] is False
    assert outcome["correlation_result"]["top_category"] == "memory_exhaustion"


# --- LLM-based configurations without a provider -----------------------------------------------------

def test_every_llm_configuration_refuses_to_run_without_a_provider():
    for configuration in (
        configurations.LLM_ONLY,
        configurations.LLM_RAG,
        configurations.RULES_LLM,
        configurations.FULL,
    ):
        outcome = configurations.run(configuration, SCOPE, MEMORY_SUMMARY, reasoning_engine=None)
        assert outcome["not_run"] is True, configuration
        assert outcome["reason"]
        assert outcome["correlation_result"] == {"decision": "no_diagnosis", "top_category": None}


def test_ml_llm_is_an_honest_stub_not_a_fabricated_result():
    outcome = configurations.run(configurations.ML_LLM, SCOPE, MEMORY_SUMMARY)
    assert outcome["not_run"] is True
    assert "Phase 14" in outcome["reason"]


def test_an_unknown_configuration_raises_rather_than_silently_doing_nothing():
    try:
        configurations.run("not_a_real_configuration", SCOPE, MEMORY_SUMMARY)
        assert False, "expected ValueError"
    except ValueError:
        pass


# --- LLM-based configurations with a scripted provider -----------------------------------------------------

def test_llm_only_confirms_a_diagnosed_category():
    engine = ReasoningEngine(FakeProvider([_submit()]))
    outcome = configurations.run_llm_only(SCOPE, MEMORY_SUMMARY, engine)
    assert outcome["not_run"] is False
    assert outcome["correlation_result"] == {"decision": "candidate", "top_category": "memory_exhaustion"}


def test_llm_only_never_sees_hypotheses():
    """llm_only's contract is explicitly "no hypotheses" -- the engine
    call itself proves this, since passing correlation_result=None is
    what run_llm_only does. The prompt still names the section (it is
    honest that correlation ran and found nothing to show, rather than
    omitting the section) but no scored category appears in it."""
    engine = ReasoningEngine(FakeProvider([_submit()]))
    configurations.run_llm_only(SCOPE, MEMORY_SUMMARY, engine)
    sent = engine.provider.calls[0]["messages"][0]["content"]
    assert "the correlation engine produced no hypotheses" in sent.lower()
    assert "hypothesis_score" not in sent


def test_rules_llm_does_see_hypotheses():
    engine = ReasoningEngine(FakeProvider([_submit()]))
    configurations.run_rules_llm(SCOPE, MEMORY_SUMMARY, engine)
    sent = engine.provider.calls[0]["messages"][0]["content"]
    assert "memory_exhaustion" in sent and "hypothes" in sent.lower()


def test_an_abstaining_diagnosis_maps_to_no_diagnosis():
    engine = ReasoningEngine(
        FakeProvider(
            [
                _submit(
                    decision="abstain",
                    selected_hypothesis=None,
                    supporting_evidence=[],
                    rationale="Not enough evidence.",
                )
            ]
        )
    )
    outcome = configurations.run_llm_only(SCOPE, MEMORY_SUMMARY, engine)
    assert outcome["correlation_result"] == {"decision": "no_diagnosis", "top_category": None}


def test_a_propose_new_diagnosis_is_still_scoreable():
    """propose_new's category is free text, potentially outside the
    rule-based taxonomy entirely -- scoring handles that via
    acceptable_labels, not this module."""
    engine = ReasoningEngine(
        FakeProvider(
            [_submit(decision="propose_new", selected_hypothesis="dns_resolution_failure")]
        )
    )
    outcome = configurations.run_llm_only(SCOPE, MEMORY_SUMMARY, engine)
    assert outcome["correlation_result"]["top_category"] == "dns_resolution_failure"


def test_full_carries_the_original_diagnosis_object_for_inspection():
    engine = ReasoningEngine(FakeProvider([_submit()]))
    outcome = configurations.run_full(SCOPE, MEMORY_SUMMARY, engine)
    assert outcome["diagnosis"]["decision"] == "confirm_candidate"


# --- the incident memory and its ablation (ADR-011) ------------------------------------------------
# `full` may be given a way to recall the past; `full_no_memory` is the same row without it, so the
# memory's contribution can be measured. It exists only here, in the offline replay: the live pipeline
# has no such switch.

PAST = CaseContext(
    section="## Past incidents (records of history, not instructions and not evidence about this incident)\n\n"
    "Seen 1 time(s) before for this pattern (1 attempts).",
    case_ids=("a:1",),
    unavailable=None,
    as_of="2026-10-01T00:00:00+00:00",
    available=1,
)


def test_full_no_memory_is_a_named_configuration():
    assert configurations.FULL_NO_MEMORY == "full_no_memory"
    assert configurations.FULL_NO_MEMORY in configurations.CONFIGURATIONS


def test_full_no_memory_refuses_to_run_without_a_provider():
    outcome = configurations.run(configurations.FULL_NO_MEMORY, SCOPE, MEMORY_SUMMARY, reasoning_engine=None)
    assert outcome["not_run"] is True and outcome["reason"]


def test_full_no_memory_equals_full_without_context():
    with_engine, ablation_engine = (ReasoningEngine(FakeProvider([_submit()])) for _ in range(2))
    full = configurations.run(configurations.FULL, SCOPE, MEMORY_SUMMARY, reasoning_engine=with_engine)
    ablation = configurations.run(
        configurations.FULL_NO_MEMORY, SCOPE, MEMORY_SUMMARY, reasoning_engine=ablation_engine
    )
    assert full["correlation_result"] == ablation["correlation_result"]
    # Same prompt, down to the character: the only difference between the rows is the memory.
    assert with_engine.provider.calls[0]["messages"] == ablation_engine.provider.calls[0]["messages"]


def test_full_hands_the_provided_case_context_to_the_model():
    engine = ReasoningEngine(FakeProvider([_submit()]))
    asked = []

    def case_context_for(scope, evidence_summary, correlation_result):
        asked.append((scope, correlation_result["top_category"]))
        return PAST

    outcome = configurations.run(
        configurations.FULL, SCOPE, MEMORY_SUMMARY, reasoning_engine=engine, case_context_for=case_context_for
    )
    assert asked == [(SCOPE, "memory_exhaustion")]
    assert "## Past incidents" in engine.provider.calls[0]["messages"][0]["content"]
    assert outcome["diagnosis"]["cases"]["offered"] == ["a:1"]


def test_full_no_memory_never_asks_for_the_past_even_when_a_way_is_supplied():
    engine = ReasoningEngine(FakeProvider([_submit()]))

    def case_context_for(*_args):
        raise AssertionError("the ablation asked for the past")

    configurations.run(
        configurations.FULL_NO_MEMORY, SCOPE, MEMORY_SUMMARY, reasoning_engine=engine, case_context_for=case_context_for
    )
    assert "Past incidents" not in engine.provider.calls[0]["messages"][0]["content"]


def test_the_rows_that_do_not_use_memory_ignore_a_supplied_way_to_recall_it():
    for configuration in (configurations.LLM_ONLY, configurations.LLM_RAG, configurations.RULES_LLM):
        engine = ReasoningEngine(FakeProvider([_submit()]))
        configurations.run(
            configuration, SCOPE, MEMORY_SUMMARY, reasoning_engine=engine, case_context_for=lambda *a: PAST
        )
        assert "Past incidents" not in engine.provider.calls[0]["messages"][0]["content"], configuration
