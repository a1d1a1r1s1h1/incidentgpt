"""The investigation workspace's node graph.

The graph is the whole pipeline, not only the parts that are built. A
responder needs to see where an incident actually got to, and a stage
that never ran has to look different from one that ran and found
nothing -- otherwise the picture implies work that did not happen.
"""
import datetime

import pytest
from incidentgpt import diagnosis, pipeline
from test_diagnosis import fallback


def _incident(**overrides):
    base = {
        "incident_id": "abc-123",
        "fingerprint": "demo:payment:memory_exhaustion:29818005",
        "status": "open",
        "detected_at": datetime.datetime(2026, 9, 10, 22, 45, tzinfo=datetime.timezone.utc),
        "enrichment_ticks": 4,
        "scope": {
            "namespace": "demo",
            "pod": "payment-abc",
            "deployment": "payment",
            "node": "worker",
            "services": ["payment"],
            "upstream_services": ["checkout"],
            "downstream_services": [],
        },
        "evidence_summary": {
            "oom_killed_count": {"value": 5, "evidence_refs": ["k8s_resource_event:1"]},
            "memory_peak_ratio": {"value": 0.98, "evidence_refs": ["prometheus:memory_ratio"]},
        },
        "evidence_pointers": {
            "trace_ids": ["t1", "t2", "t3"],
            "k8s_event_ids": [1, 2],
            "pods": ["payment-abc"],
            "loki_query": '{namespace="demo"}',
            "prometheus_queries": {"memory_ratio": "...", "cpu_usage_ratio": "..."},
            "window": {"start": "2026-09-10T22:35:00+00:00", "end": "2026-09-10T22:47:00+00:00"},
        },
        "correlation_result": {
            "top_category": "memory_exhaustion",
            "top_score": 0.76,
            "decision": "candidate",
            "abstain_threshold": 0.35,
            "correlation_version": "1.2",
            "hypotheses": [
                {
                    "category": "memory_exhaustion",
                    "hypothesis_score": 0.76,
                    "signals": [
                        {"name": "oom_killed", "activation": 1.0, "contribution": 0.45}
                    ],
                },
                {"category": "cpu_throttling", "hypothesis_score": 0.10, "signals": []},
            ],
        },
    }
    base.update(overrides)
    return base


def _by_id(graph):
    return {node["id"]: node for node in graph["nodes"]}


# --- shape ------------------------------------------------------------


def test_the_graph_covers_the_whole_pipeline_in_order():
    graph = pipeline.build_graph(_incident())
    assert [node["id"] for node in graph["nodes"]] == [
        "alert_trigger",
        "incident_scope",
        "metrics",
        "logs",
        "traces",
        "k8s_events",
        "deploy_history",
        "context_builder",
        "correlation",
        "hypotheses",
        "rag",
        "llm_reasoning",
        "diagnosis",
        "remediation_plan",
        "policy_check",
        "approval",
        "execute",
        "verify",
    ]


def test_the_five_telemetry_sources_all_feed_the_context_builder():
    graph = pipeline.build_graph(_incident())
    into_builder = {source for source, target in graph["edges"] if target == "context_builder"}
    assert into_builder == {"metrics", "logs", "traces", "k8s_events", "deploy_history"}


def test_scope_fans_out_to_every_telemetry_source():
    graph = pipeline.build_graph(_incident())
    from_scope = {target for source, target in graph["edges"] if source == "incident_scope"}
    assert from_scope == {"metrics", "logs", "traces", "k8s_events", "deploy_history"}


def test_every_edge_connects_two_real_nodes():
    graph = pipeline.build_graph(_incident())
    ids = {node["id"] for node in graph["nodes"]}
    for source, target in graph["edges"]:
        assert source in ids and target in ids, (source, target)


def test_every_node_has_a_position_so_the_canvas_can_lay_it_out():
    graph = pipeline.build_graph(_incident())
    for node in graph["nodes"]:
        assert isinstance(node["x"], (int, float))
        assert isinstance(node["y"], (int, float))


# --- live data on the nodes -------------------------------------------


def test_the_alert_trigger_names_what_opened_the_incident():
    node = _by_id(pipeline.build_graph(_incident()))["alert_trigger"]
    assert any("memory_exhaustion" in line for line in node["lines"])


def test_scope_shows_the_workload_and_its_dependencies():
    node = _by_id(pipeline.build_graph(_incident()))["incident_scope"]
    joined = " ".join(node["lines"])
    assert "payment-abc" in joined
    assert "checkout" in joined


def test_telemetry_nodes_report_what_was_actually_collected():
    nodes = _by_id(pipeline.build_graph(_incident()))
    assert any("3" in line for line in nodes["traces"]["lines"]), "3 traces"
    assert any("2" in line for line in nodes["k8s_events"]["lines"]), "2 event rows"
    assert any("2" in line for line in nodes["metrics"]["lines"]), "2 queries"


def test_the_context_builder_reports_its_features_and_ticks():
    node = _by_id(pipeline.build_graph(_incident()))["context_builder"]
    joined = " ".join(node["lines"])
    assert "2" in joined, "two features extracted"
    assert "4" in joined, "four enrichment ticks"


def test_the_correlation_node_carries_the_ranked_hypotheses():
    node = _by_id(pipeline.build_graph(_incident()))["hypotheses"]
    joined = " ".join(node["lines"])
    assert "memory_exhaustion" in joined
    assert "0.76" in joined
    assert "cpu_throttling" in joined


def test_the_diagnosis_node_names_the_leading_cause():
    node = _by_id(pipeline.build_graph(_incident()))["diagnosis"]
    assert any("memory_exhaustion" in line for line in node["lines"])


# --- honest status ----------------------------------------------------


def test_stages_that_ran_are_marked_complete():
    nodes = _by_id(pipeline.build_graph(_incident()))
    for stage in ("alert_trigger", "incident_scope", "context_builder", "correlation"):
        assert nodes[stage]["status"] == "complete", stage


def test_the_llm_stage_is_unavailable_rather_than_showing_a_confidence():
    """The Reasoning Engine is built and unit-tested but not wired into
    the live pipeline. A number here would be invented."""
    node = _by_id(pipeline.build_graph(_incident()))["llm_reasoning"]
    assert node["status"] == "unavailable"
    assert "not enabled" in " ".join(node["lines"]).lower()


# --- when the AI is in charge but left no run (ADR-010) -----------------------------------------
#
# In rules mode the AI really is not enabled, and the stages above say so. In `ai` mode that text is
# false: both stages are wired, and for this incident the AI did not run, did not answer, or is working.

SWITCHED_OFF = ("not enabled", "not wired", "no confidence computed")


def _ai_mode(**incident):
    return _by_id(pipeline.build_graph(_incident(**incident), mode="ai"))


@pytest.mark.parametrize(
    "reason, text",
    [
        ("not_run", "the AI did not run for this incident"),
        ("timeout", "the AI did not answer in time"),
        ("ai_failed", "the AI call failed"),
        ("ungrounded", "the AI's answer was not used"),
    ],
)
def test_ai_mode_says_why_there_is_no_run_and_never_that_the_ai_is_off(reason, text):
    nodes = _ai_mode(diagnosis=fallback(reason))
    for stage in ("rag", "llm_reasoning"):
        assert nodes[stage]["status"] == "unavailable", stage
        assert nodes[stage]["lines"] == [text], stage
        assert not any(word in text for word in SWITCHED_OFF)


@pytest.mark.parametrize(
    "ticks, label",
    [(4, diagnosis.LABEL_PENDING_AI), (1, diagnosis.LABEL_PENDING_EVIDENCE)],
)
def test_ai_mode_shows_the_stages_as_pending_while_the_ai_is_working(ticks, label):
    nodes = _ai_mode(diagnosis=None, enrichment_ticks=ticks)
    for stage in ("rag", "llm_reasoning"):
        assert nodes[stage] == {**nodes[stage], "status": "pending", "lines": [label]}, stage


def test_ai_mode_pending_stages_are_not_where_the_incident_got_to():
    graph = pipeline.build_graph(_incident(diagnosis=None), mode="ai")
    current = [node["id"] for node in graph["nodes"] if node.get("current")]
    assert "rag" not in current and "llm_reasoning" not in current


def test_rules_mode_keeps_the_old_text_because_it_is_true_there():
    for incident in (_incident(), _incident(correlation_result=None, enrichment_ticks=0)):
        nodes = _by_id(pipeline.build_graph(incident, mode="rules"))
        assert nodes["rag"]["lines"] == ["retrieval built, not wired into the live pipeline"]
        assert nodes["llm_reasoning"]["lines"] == [
            "LLM reasoning not enabled - no confidence computed"
        ]
        assert nodes["llm_reasoning"]["status"] == "unavailable"


def test_a_recorded_run_wins_over_the_fallback_reason():
    shadow = {
        "event_id": 3,
        "payload": {
            "mode": "shadow",
            "result": {
                "decision": "confirm_candidate",
                "selected_hypothesis": "memory_exhaustion",
                "reasoning_confidence": 0.85,
                "grounding": {"grounded": True, "problems": []},
                "provider": {"name": "ollama", "model": "qwen2.5:7b-instruct"},
                "retrieval": {"enabled": True, "chunk_ids": ["m#0"], "knowledge_versions": ["1.0"]},
            },
        },
    }
    graph = pipeline.build_graph(_incident(diagnosis=fallback("timeout")), shadow=shadow, mode="ai")
    nodes = _by_id(graph)
    assert nodes["llm_reasoning"]["lines"][0] == "selected memory_exhaustion (0.85)"
    assert "the AI did not answer in time" not in nodes["rag"]["lines"]


# --- shadow reasoning (ADR-007) -----------------------------------------------------

NOTE = "shadow - not the diagnosis"


def _shadow(**result):
    """A `reasoning_shadow` event row as detector/reasoning repository returns it."""
    body = {
        "decision": "confirm_candidate",
        "selected_hypothesis": "memory_exhaustion",
        "reasoning_confidence": 0.85,
        "grounding": {"grounded": True, "problems": []},
        "provider": {"name": "ollama", "model": "qwen2.5:7b-instruct"},
        "retrieval": {
            "enabled": True,
            "chunk_ids": ["memory_exhaustion#0", "memory_exhaustion#1"],
            "knowledge_versions": ["1.0"],
        },
    }
    body.update(result)
    return {"event_id": 3, "payload": {"mode": "shadow", "result": body}}


def test_without_a_shadow_result_retrieval_and_the_llm_say_they_are_not_wired():
    nodes = _by_id(pipeline.build_graph(_incident()))
    for node_id in ("rag", "llm_reasoning"):
        assert nodes[node_id]["status"] == "unavailable"
        assert "shadow" not in nodes[node_id]


def test_a_shadow_result_lights_retrieval_and_the_llm_and_labels_them_shadow():
    nodes = _by_id(pipeline.build_graph(_incident(), shadow=_shadow()))
    rag, llm = nodes["rag"], nodes["llm_reasoning"]
    assert rag["status"] == "complete" and rag["lines"][:2] == ["2 runbook chunks", "knowledge 1.0"]
    assert llm["status"] == "complete"
    assert llm["lines"][:3] == [
        "selected memory_exhaustion (0.85)",
        "citations grounded",
        "ollama:qwen2.5:7b-instruct",
    ]
    for node in (rag, llm):
        assert node["shadow"] is True and node["lines"][-1] == NOTE


def test_a_shadow_result_does_not_touch_the_diagnosis_or_any_other_stage():
    plain = _by_id(pipeline.build_graph(_incident()))
    shadowed = _by_id(pipeline.build_graph(_incident(), shadow=_shadow(selected_hypothesis="cpu_throttling")))
    assert shadowed["diagnosis"] == plain["diagnosis"]
    assert "rules only - no LLM involved" in shadowed["diagnosis"]["lines"]
    for node_id, node in shadowed.items():
        if node_id not in ("rag", "llm_reasoning"):
            assert node == plain[node_id], node_id
            assert "shadow" not in node


def test_a_shadow_stage_is_never_the_current_stage():
    graph = pipeline.build_graph(_incident(), shadow=_shadow())
    current = [node["id"] for node in graph["nodes"] if node["current"]]
    assert len(current) == 1 and current[0] not in ("rag", "llm_reasoning")


def test_a_shadow_stage_is_not_the_current_stage_even_when_nothing_later_ran():
    # A shadow row for an incident with no correlation yet: the incident did not get as far as the model.
    incident = _incident(correlation_result=None, evidence_summary=None, evidence_pointers=None)
    graph = pipeline.build_graph(incident, shadow=_shadow())
    nodes = _by_id(graph)
    assert nodes["llm_reasoning"]["status"] == "complete"
    assert [n["id"] for n in graph["nodes"] if n["current"]] == ["incident_scope"]


def test_an_llm_that_abstained_is_shown_as_abstained():
    node = _by_id(pipeline.build_graph(_incident(), shadow=_shadow(decision="abstain")))["llm_reasoning"]
    assert node["status"] == "abstained" and node["lines"][0] == "abstained"


def test_an_llm_answer_that_fails_the_grounding_check_says_so():
    node = _by_id(
        pipeline.build_graph(_incident(), shadow=_shadow(grounding={"grounded": False, "problems": ["x"]}))
    )["llm_reasoning"]
    assert "grounding check failed" in node["lines"]


def test_a_missing_grounding_check_is_reported_as_not_reported_not_as_ungrounded():
    node = _by_id(pipeline.build_graph(_incident(), shadow=_shadow(grounding={})))["llm_reasoning"]
    assert "grounding not reported" in node["lines"]
    assert "grounding check failed" not in node["lines"]


def test_retrieval_that_failed_or_found_nothing_is_not_shown_as_complete():
    failed = _shadow(retrieval={"enabled": True, "error": True})
    empty = _shadow(retrieval={"enabled": True, "chunk_ids": [], "knowledge_versions": []})
    off = _shadow(retrieval={"enabled": False})
    assert _by_id(pipeline.build_graph(_incident(), shadow=failed))["rag"]["status"] == "failed"
    assert _by_id(pipeline.build_graph(_incident(), shadow=empty))["rag"]["status"] == "empty"
    assert _by_id(pipeline.build_graph(_incident(), shadow=off))["rag"]["status"] == "unavailable"


def test_a_malformed_shadow_payload_never_raises():
    bad_results = {"retrieval": "x", "provider": 3, "grounding": []}
    for payload in (None, "text", {"result": "text"}, {"result": bad_results}):
        graph = pipeline.build_graph(_incident(), shadow={"event_id": 1, "payload": payload})
        nodes = _by_id(graph)
        assert nodes["rag"]["shadow"] is True and nodes["llm_reasoning"]["shadow"] is True


# --- remediation stages (Phase 12) -------------------------------------------------

def test_remediation_plan_is_pending_before_a_category_exists():
    incident = _incident(correlation_result={"top_category": None, "top_score": 0.1, "hypotheses": []})
    node = _by_id(pipeline.build_graph(incident))["remediation_plan"]
    assert node["status"] == "pending"


def test_remediation_plan_names_the_recommended_action():
    """_incident()'s fixture diagnoses memory_exhaustion with no
    correlated deploy in evidence -- restart_pod is the runbook's
    default candidate for that shape."""
    node = _by_id(pipeline.build_graph(_incident()))["remediation_plan"]
    assert node["status"] == "complete"
    assert any("restart_pod" in line for line in node["lines"])


def test_remediation_plan_is_abstained_when_the_catalog_defines_no_safe_action():
    """network_latency's runbook is explicit that restarting the victim
    moves the problem rather than fixing it -- the workspace must not
    show a plan that was never proposed."""
    incident = _incident(
        correlation_result={"top_category": "network_latency", "top_score": 0.6, "hypotheses": []}
    )
    node = _by_id(pipeline.build_graph(incident))["remediation_plan"]
    assert node["status"] == "abstained"
    assert "restarting" in " ".join(node["lines"]).lower() or "moves the problem" in " ".join(node["lines"]).lower()


def test_policy_check_is_pending_without_an_actionable_plan():
    incident = _incident(correlation_result={"top_category": None, "top_score": 0.1, "hypotheses": []})
    node = _by_id(pipeline.build_graph(incident))["policy_check"]
    assert node["status"] == "pending"


def test_policy_check_allows_a_plan_within_policy():
    node = _by_id(pipeline.build_graph(_incident()))["policy_check"]
    assert node["status"] == "complete"
    assert "allow" in " ".join(node["lines"]).lower()


def test_policy_check_denies_a_plan_outside_its_scope():
    """A target outside the incident's own scope is always denied,
    regardless of category -- this exercises the deny path without
    depending on namespace configuration the fixture might not set up."""
    incident = _incident(
        scope={"namespace": "demo", "deployment": "payment", "pod": "payment-abc"},
        correlation_result={"top_category": "memory_exhaustion", "top_score": 0.8, "hypotheses": []},
    )
    # Force a target mismatch by asking about a workload this incident
    # never concerned -- simulated by clearing the deployment scope
    # field the Planner reads, so its target comes back None while
    # scope_policy still expects the real deployment.
    incident["scope"]["deployment"] = None
    node = _by_id(pipeline.build_graph(incident))["policy_check"]
    assert node["status"] == "denied"


def test_approval_is_pending_until_a_human_acts():
    node = _by_id(pipeline.build_graph(_incident()))["approval"]
    assert node["status"] == "pending"


def test_approval_reflects_a_recorded_approval():
    incident = _incident(
        remediation_outcome={"approval": {"decision": "approved", "actor_id": "adarsh"}}
    )
    node = _by_id(pipeline.build_graph(incident))["approval"]
    assert node["status"] == "complete"
    assert "adarsh" in " ".join(node["lines"])


def test_approval_reflects_a_recorded_rejection():
    incident = _incident(
        remediation_outcome={"approval": {"decision": "rejected", "actor_id": "adarsh"}}
    )
    node = _by_id(pipeline.build_graph(incident))["approval"]
    assert node["status"] == "rejected"


def test_execute_is_pending_until_something_was_approved():
    node = _by_id(pipeline.build_graph(_incident()))["execute"]
    assert node["status"] == "pending"


def test_execute_reports_a_successful_application():
    incident = _incident(
        remediation_outcome={"execution": {"applied": True, "action": "restart_pod", "target": "payment"}}
    )
    node = _by_id(pipeline.build_graph(incident))["execute"]
    assert node["status"] == "complete"


def test_execute_reports_a_failure_distinctly_from_pending():
    incident = _incident(
        remediation_outcome={"execution": {"applied": False, "error": "422 dry run rejected"}}
    )
    node = _by_id(pipeline.build_graph(incident))["execute"]
    assert node["status"] == "failed"
    assert "dry run rejected" in " ".join(node["lines"])


def test_verify_is_pending_until_execution_completes():
    node = _by_id(pipeline.build_graph(_incident()))["verify"]
    assert node["status"] == "pending"


def test_verify_reports_a_confirmed_recovery():
    incident = _incident(
        remediation_outcome={
            "verification": {"remediation_verified": True, "trigger_signal_recovered": True}
        }
    )
    node = _by_id(pipeline.build_graph(incident))["verify"]
    assert node["status"] == "complete"


def test_verify_reports_a_failed_recovery_distinctly():
    incident = _incident(
        remediation_outcome={
            "verification": {
                "remediation_verified": False,
                "trigger_signal_recovered": False,
                "reason": "the triggering signal had not recovered",
            }
        }
    )
    node = _by_id(pipeline.build_graph(incident))["verify"]
    assert node["status"] == "failed"
    assert "had not recovered" in " ".join(node["lines"])


def test_an_abstention_is_shown_as_an_abstention_not_a_diagnosis():
    incident = _incident(
        correlation_result={
            "top_category": None,
            "top_score": 0.28,
            "decision": "no_diagnosis",
            "abstain_threshold": 0.35,
            "hypotheses": [
                {"category": "cpu_throttling", "hypothesis_score": 0.28, "signals": []}
            ],
        }
    )
    node = _by_id(pipeline.build_graph(incident))["diagnosis"]
    assert node["status"] == "abstained"
    assert "abstain" in " ".join(node["lines"]).lower()


def test_a_stage_that_has_not_run_yet_is_pending():
    """An incident still gathering evidence has not reached correlation.
    Marking it complete would claim a result that does not exist."""
    incident = _incident(enrichment_ticks=1, correlation_result=None)
    nodes = _by_id(pipeline.build_graph(incident))
    assert nodes["correlation"]["status"] == "pending"
    assert nodes["hypotheses"]["status"] == "pending"


def test_telemetry_that_returned_nothing_is_empty_not_complete():
    """A source that produced no data did run -- but "complete" next to
    a zero invites reading it as "nothing was wrong there"."""
    incident = _incident(evidence_pointers={"trace_ids": [], "k8s_event_ids": []})
    nodes = _by_id(pipeline.build_graph(incident))
    assert nodes["traces"]["status"] == "empty"


def test_exactly_one_node_is_the_current_stage():
    graph = pipeline.build_graph(_incident())
    current = [node for node in graph["nodes"] if node.get("current")]
    assert len(current) == 1


# --- every incident, whatever state it is in --------------------------


def test_a_bare_incident_still_produces_a_whole_graph():
    """An incident detected a second ago has no scope, no evidence and
    no correlation. The workspace is how a responder watches it fill in,
    so it has to render at exactly the moment there is least to show."""
    graph = pipeline.build_graph(
        {
            "incident_id": "new",
            "fingerprint": "demo:payment:memory_exhaustion:1",
            "detected_at": datetime.datetime.now(datetime.timezone.utc),
        }
    )
    assert len(graph["nodes"]) == len(pipeline.STAGES)
    nodes = _by_id(graph)
    assert nodes["alert_trigger"]["status"] == "complete"
    assert nodes["incident_scope"]["status"] == "pending"
    assert nodes["context_builder"]["status"] == "pending"
    assert len([n for n in graph["nodes"] if n["current"]]) == 1


def test_an_incident_whose_scope_never_resolved_still_renders():
    """Scope computation reads live cluster state for a pod that may
    already be gone -- that is an expected failure, not a broken
    incident, and two of them exist in the database."""
    graph = pipeline.build_graph(
        {
            "incident_id": "x",
            "fingerprint": "demo:payment:memory_exhaustion:1",
            "detected_at": datetime.datetime.now(datetime.timezone.utc),
            "scope": None,
            "evidence_summary": {"oom_killed_count": {"value": 1, "evidence_refs": []}},
            "correlation_result": {"top_category": None, "top_score": 0.1,
                                   "hypotheses": []},
        }
    )
    nodes = _by_id(graph)
    assert nodes["incident_scope"]["status"] == "pending"
    assert nodes["diagnosis"]["status"] == "abstained"


def test_missing_keys_never_raise():
    """The row shape has grown across phases, so older records lack keys
    newer ones have. A workspace that raises on those is a workspace
    that cannot open most of the history."""
    for incident in (
        {"incident_id": "a", "detected_at": datetime.datetime.now(datetime.timezone.utc)},
        {"incident_id": "b", "fingerprint": None,
         "detected_at": datetime.datetime.now(datetime.timezone.utc),
         "scope": {}, "evidence_summary": {}, "evidence_pointers": {},
         "correlation_result": {}},
    ):
        graph = pipeline.build_graph(incident)
        assert len(graph["nodes"]) == len(pipeline.STAGES)


# --- rules-mode characterization (ADR-010) ----------------------------------------------------------
# Pins the diagnosis display exactly as it was before the effective-diagnosis seam was wired in. In rules
# mode (the default) none of this may change.


def test_rules_mode_graph_diagnosis_node_unchanged():
    node = _by_id(pipeline.build_graph(_incident()))["diagnosis"]
    assert node["status"] == "complete"
    assert node["lines"] == ["memory_exhaustion", "score 0.7600", "rules only - no LLM involved"]

    abstained = _incident(
        correlation_result={
            "top_category": None,
            "top_score": 0.28,
            "decision": "no_diagnosis",
            "abstain_threshold": 0.35,
            "hypotheses": [{"category": "cpu_throttling", "hypothesis_score": 0.28, "signals": []}],
        }
    )
    node = _by_id(pipeline.build_graph(abstained))["diagnosis"]
    assert node["status"] == "abstained"
    assert node["lines"] == ["abstained - evidence below threshold", "top score 0.2800"]

    pending = _incident(enrichment_ticks=1, correlation_result=None)
    node = _by_id(pipeline.build_graph(pending))["diagnosis"]
    assert node["status"] == "pending"
    assert node["lines"] == ["no conclusion yet"]


def test_rules_mode_remediation_stages_unchanged():
    assert pipeline.remediation_stages(_incident()) == {
        "remediation_plan": {"status": "complete", "lines": ["restart_pod -> payment", "risk LOW"]},
        "policy_check": {
            "status": "complete",
            "lines": ["allowed - awaiting human approval", "risk LOW"],
        },
        "approval": {"status": "pending", "lines": ["awaiting a human decision"]},
        "execute": {"status": "pending", "lines": ["nothing approved yet"]},
        "verify": {"status": "pending", "lines": ["nothing executed yet"]},
    }
    abstained = pipeline.remediation_stages(
        _incident(correlation_result={"top_category": None, "decision": "no_diagnosis", "hypotheses": []})
    )
    assert abstained["remediation_plan"] == {"status": "pending", "lines": ["waiting for a diagnosis"]}
    assert abstained["policy_check"] == {"status": "pending", "lines": ["nothing to check yet"]}
