"""Specifies the Remediation Planner: category -> candidate action(s).

Deterministic-first, per the design spec. Every case here is drawn
from the "Known remediations" section already committed in each
runbook (knowledge/runbooks/<category>/runbook.md) -- the planner's
catalog is not invented independently of that text, it encodes it.
"""
from __future__ import annotations

from incidentgpt.remediation import planner


def _evidence(recent_deploy=False, restart_spike=0, replicas=2):
    return {
        "recent_deploy_diff": {"value": recent_deploy, "evidence_refs": ["k8s_resource_event:1"]},
        "restart_delta": {"value": restart_spike, "evidence_refs": []},
    }


def _scope(workload="checkout", replicas=2):
    return {"deployment": workload, "current_replicas": replicas}


# --- memory_exhaustion -------------------------------------------------

def test_memory_exhaustion_without_a_recent_deploy_recommends_a_restart():
    plan = planner.plan_remediation("memory_exhaustion", _scope(), _evidence())
    assert plan["action"] == "restart_pod"
    assert plan["risk_level"] == "LOW"
    assert plan["target"] == "checkout"


def test_memory_exhaustion_after_a_correlated_deploy_recommends_a_rollback_instead():
    plan = planner.plan_remediation(
        "memory_exhaustion", _scope(), _evidence(recent_deploy=True)
    )
    assert plan["action"] == "rollback_deployment"
    assert plan["risk_level"] == "MEDIUM"
    # The runbook-safe fallback is not silently discarded -- it stays
    # visible as an alternative so a human reviewing the plan can see
    # what else was considered.
    assert "restart_pod" in [alt["action"] for alt in plan["alternatives"]]


def test_memory_exhaustion_restart_alone_is_not_evidence_the_cause_is_fixed():
    """Matches the runbook's caveat verbatim in spirit: restart success
    and diagnosis correctness are recorded separately."""
    plan = planner.plan_remediation("memory_exhaustion", _scope(), _evidence())
    assert "does not" in plan["rationale"] or "not confirm" in plan["rationale"]


# --- cpu_throttling ------------------------------------------------------

def test_cpu_throttling_without_a_recent_deploy_recommends_scaling_up():
    plan = planner.plan_remediation("cpu_throttling", _scope(), _evidence())
    assert plan["action"] == "scale_replicas"
    assert plan["parameters"]["target_replicas"] > plan["parameters"]["current_replicas"]


def test_cpu_throttling_after_a_correlated_deploy_recommends_a_rollback_instead():
    plan = planner.plan_remediation(
        "cpu_throttling", _scope(), _evidence(recent_deploy=True)
    )
    assert plan["action"] == "rollback_deployment"


# --- failed_deployment -----------------------------------------------

def test_failed_deployment_recommends_a_rollback():
    plan = planner.plan_remediation("failed_deployment", _scope(), _evidence())
    assert plan["action"] == "rollback_deployment"
    assert plan["risk_level"] == "MEDIUM"


# --- categories with no safe automated action -------------------------

def test_network_latency_has_no_automated_remediation():
    """The runbook is explicit that restarting the victim moves the
    problem rather than fixing it -- the planner must not invent an
    action the runbook itself warns against."""
    plan = planner.plan_remediation("network_latency", _scope(), _evidence())
    assert plan["action"] is None
    assert plan["no_action_reason"]
    assert plan["alternatives"] == []


def test_dependency_outage_has_no_automated_remediation():
    """The fault lives in a dependency this service does not own --
    restarting the caller destroys the evidence of who was failing."""
    plan = planner.plan_remediation("dependency_outage", _scope(), _evidence())
    assert plan["action"] is None
    assert plan["no_action_reason"]


# --- categories outside the catalog entirely --------------------------

def test_an_unregistered_category_has_no_plan_rather_than_a_guess():
    plan = planner.plan_remediation("dns_failure", _scope(), _evidence())
    assert plan["action"] is None
    assert "not in the remediation catalog" in plan["no_action_reason"]


def test_no_category_at_all_short_circuits_to_no_plan():
    """An abstained or still-correlating incident has nothing to plan
    against yet -- this is a routine state, not a lookup failure, and
    is worded differently from the unregistered-category case above."""
    plan = planner.plan_remediation(None, _scope(), _evidence())
    assert plan["action"] is None
    assert plan["no_action_reason"]


# --- scale_replicas bounds ---------------------------------------------

def test_scale_replicas_is_capped_rather_than_unbounded():
    plan = planner.plan_remediation(
        "cpu_throttling", _scope(replicas=planner.MAX_REPLICAS), _evidence()
    )
    assert plan["action"] is None or plan["parameters"]["target_replicas"] <= planner.MAX_REPLICAS


def test_scale_replicas_never_recommends_scaling_down():
    plan = planner.plan_remediation("cpu_throttling", _scope(replicas=5), _evidence())
    assert plan["parameters"]["target_replicas"] >= plan["parameters"]["current_replicas"]


# --- traceability --------------------------------------------------------

def test_every_plan_records_the_category_it_was_built_for():
    plan = planner.plan_remediation("memory_exhaustion", _scope(), _evidence())
    assert plan["category"] == "memory_exhaustion"


def test_a_plan_with_no_workload_in_scope_still_returns_a_shape_the_caller_can_render():
    plan = planner.plan_remediation("memory_exhaustion", {}, _evidence())
    assert plan["action"] == "restart_pod"
    assert plan["target"] is None
