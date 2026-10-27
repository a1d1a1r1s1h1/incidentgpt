"""What the graph, the remediation stages and the narrative show when the AI makes the diagnosis (ADR-010).

The rules-mode counterparts are pinned in test_pipeline_graph.py and test_narrative.py; this file is the AI
half of the same contract: the AI's record is the diagnosis, a fallback says which rules answered and why, and
the plan comes from the effective category, never from a rules category the AI disagreed with.
"""
from __future__ import annotations

from incidentgpt import diagnosis, narrative, pipeline, triage
from test_diagnosis import RULES_NAMED, ai_record, decide, fallback
from test_pipeline_graph import NOTE, _by_id, _incident, _shadow

MODEL = "lovable-gateway:google/gemini-3.8-flash"


def _node(incident, node_id="diagnosis", **kwargs):
    return _by_id(pipeline.build_graph(incident, **kwargs))[node_id]


# --- the diagnosis node -----------------------------------------------------------------------


def test_ai_diagnosed_graph_node():
    node = _node(_incident(diagnosis=ai_record()), mode="ai")
    assert node["status"] == "complete"
    assert node["lines"] == ["cpu_throttling", "confidence 0.85", f"AI diagnosis - {MODEL}"]


def test_ai_abstained_graph_node():
    record = ai_record(status="abstained", category=None, decision="abstain")
    node = _node(_incident(diagnosis=record), mode="ai")
    assert node["status"] == "abstained"
    assert node["lines"] == ["AI abstained", MODEL]


def test_ai_proposed_graph_node():
    record = ai_record(status="proposed", category=None, proposed_cause="dns_failure", decision="propose_new")
    node = _node(_incident(diagnosis=record), mode="ai")
    assert node["status"] == "complete"
    assert node["lines"] == ["proposed: dns_failure", "not in the remediation catalog", "AI proposes"]


def test_ai_pending_graph_node():
    node = _node(_incident(), mode="ai")
    assert node["status"] == "pending"
    assert node["lines"] == ["the AI is reasoning"]


def test_ai_pending_while_evidence_is_still_arriving():
    node = _node(_incident(enrichment_ticks=2), mode="ai")
    assert node["lines"] == ["gathering evidence"]


def test_fallback_graph_node_shows_rules_score_and_label():
    node = _node(_incident(diagnosis=fallback("timeout")), mode="ai")
    assert node["status"] == "complete"
    assert node["lines"] == ["memory_exhaustion", "score 0.7600", "rules (AI unavailable)"]


def test_ungrounded_fallback_says_so():
    node = _node(_incident(diagnosis=fallback("ungrounded")), mode="ai")
    assert node["lines"][-1] == "rules (AI answer ungrounded)"


# --- the AI cards ------------------------------------------------------------------------------


def test_ai_diagnosis_feeds_llm_nodes():
    nodes = _by_id(
        pipeline.build_graph(
            _incident(diagnosis=ai_record()), shadow=_shadow(selected_hypothesis="cpu_throttling"), mode="ai"
        )
    )
    for node_id in ("rag", "llm_reasoning"):
        assert "shadow" not in nodes[node_id], node_id
        assert nodes[node_id]["lines"][-1] == "feeds the diagnosis", node_id


def test_fallback_keeps_llm_nodes_shadow():
    nodes = _by_id(
        pipeline.build_graph(_incident(diagnosis=fallback("timeout")), shadow=_shadow(), mode="ai")
    )
    for node_id in ("rag", "llm_reasoning"):
        assert nodes[node_id]["shadow"] is True and nodes[node_id]["lines"][-1] == NOTE


# --- the plan follows the effective category ---------------------------------------------------


def test_plan_stage_uses_ai_category_not_rules():
    stages = pipeline.remediation_stages(_incident(diagnosis=ai_record()), mode="ai")
    assert stages["remediation_plan"]["lines"][0] == "scale_replicas -> payment"


def test_plan_stage_for_a_proposed_cause_says_it_is_not_in_the_catalog():
    record = ai_record(status="proposed", category=None, proposed_cause="dns_failure")
    stages = pipeline.remediation_stages(_incident(diagnosis=record), mode="ai")
    assert stages["remediation_plan"] == {"status": "abstained", "lines": ["not in the remediation catalog"]}
    assert stages["policy_check"] == {"status": "pending", "lines": ["nothing to check yet"]}


def test_plan_stage_for_an_ai_abstention_has_no_plan():
    record = ai_record(status="abstained", category=None)
    stages = pipeline.remediation_stages(_incident(diagnosis=record), mode="ai")
    assert stages["remediation_plan"] == {
        "status": "abstained",
        "lines": ["the AI abstained - nothing to plan"],
    }


def test_plan_stage_waits_while_the_ai_is_reasoning():
    stages = pipeline.remediation_stages(_incident(), mode="ai")
    assert stages["remediation_plan"] == {"status": "pending", "lines": ["waiting for a diagnosis"]}


# --- the narrative -----------------------------------------------------------------------------


def test_narrative_verdict_uses_ai_rationale():
    eff = decide(ai=ai_record())
    result = narrative.verdict(RULES_NAMED, eff)
    assert result["decided"] is True
    assert result["category"] == "cpu_throttling"
    assert result["score"] == 0.85
    assert "Most likely the service is being held back by its CPU limit." in result["summary"]
    assert "Throttling is at 90 percent." in result["summary"]
    assert result["next_step"] == narrative.CATEGORY_PLAIN["cpu_throttling"][1]


def test_narrative_ai_abstention_is_not_dressed_up_as_an_answer():
    eff = decide(ai=ai_record(status="abstained", category=None))
    result = narrative.verdict(RULES_NAMED, eff)
    assert result["decided"] is False and result["category"] is None
    assert "chose not to name a cause" in result["summary"]
    assert result["next_step"] == "Read the evidence below and decide by hand."


def test_narrative_pending_says_ai_is_reasoning():
    result = narrative.verdict(RULES_NAMED, decide())
    assert result["decided"] is False
    assert result["summary"] == "The AI is still reasoning about the evidence."


def test_narrative_without_an_effective_diagnosis_is_the_rules_verdict():
    assert narrative.verdict(RULES_NAMED, None) == narrative.verdict(RULES_NAMED)


def test_contradictions_follow_the_effective_category():
    summary = {"oom_killed_count": {"value": 0, "evidence_refs": []}}
    eff = decide(ai=ai_record(category="memory_exhaustion"))
    against = narrative.contradictions(summary, {"top_category": "failed_deployment"}, eff)
    assert any("Nothing was actually killed" in line for line in against)


def test_summarise_passes_the_effective_diagnosis_through():
    eff = decide(ai=ai_record())
    story = narrative.summarise({}, {}, RULES_NAMED, eff)
    assert story["verdict"]["category"] == "cpu_throttling"


# --- list rows -----------------------------------------------------------------------------------


def _row(**overrides):
    row = {
        "diagnosis": "memory_exhaustion",
        "rules_category": "memory_exhaustion",
        "decision": "candidate",
        "ai_diagnosis": None,
        "enrichment_ticks": 4,
        "top_score": "0.77",
    }
    row.update(overrides)
    return row


def test_with_effective_diagnosis_overrides_row_category():
    [row] = triage.with_effective_diagnosis([_row(ai_diagnosis=ai_record())], mode="ai")
    assert row["diagnosis"] == "cpu_throttling"
    assert (row["diagnosis_state"], row["diagnosis_source"], row["diagnosis_label"]) == (
        "diagnosed", "ai", "AI diagnosis"
    )


def test_with_effective_diagnosis_clears_the_category_for_an_ai_abstention():
    abstained = ai_record(status="abstained", category=None)
    [row] = triage.with_effective_diagnosis([_row(ai_diagnosis=abstained)], mode="ai")
    assert row["diagnosis"] is None and row["diagnosis_state"] == "abstained"


def test_with_effective_diagnosis_keeps_the_rules_category_in_rules_mode():
    [row] = triage.with_effective_diagnosis([_row()], mode="rules")
    assert row["diagnosis"] == "memory_exhaustion"
    assert (row["diagnosis_source"], row["diagnosis_label"]) == ("rules", diagnosis.LABEL_RULES)


def test_with_effective_diagnosis_does_not_mutate_its_input():
    original = _row()
    triage.with_effective_diagnosis([original], mode="ai")
    assert original == _row()
