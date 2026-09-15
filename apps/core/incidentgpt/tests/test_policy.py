"""Specifies the Policy Engine: every remediation plan is checked
against a fixed pipeline of independent gates before a human ever sees
an Approve button. Per the design spec, every gate fails closed --
unknown action, unknown target, missing parameter, or a policy error
all deny rather than defaulting to allow.
"""
from __future__ import annotations

from incidentgpt.policy import engine
from incidentgpt.remediation.catalog import MAX_REPLICAS


def _plan(action="restart_pod", target="checkout", parameters=None, risk_level="LOW"):
    return {
        "action": action,
        "target": target,
        "parameters": parameters or {},
        "risk_level": risk_level,
        "rationale": "test",
    }


def _incident(namespace="demo", deployment="checkout"):
    return {"scope": {"namespace": namespace, "deployment": deployment}}


FULL_RBAC = {
    "restart_pod": {"delete"},
    "rollback_deployment": {"get", "patch"},
    "scale_replicas": {"get", "patch"},
}


# --- action_catalog -----------------------------------------------------

def test_a_plan_with_no_action_is_denied_rather_than_evaluated():
    decision = engine.evaluate(_incident(), {**_plan(), "action": None}, granted_verbs=FULL_RBAC)
    assert decision["allowed"] is False
    assert "no action" in " ".join(decision["violations"]).lower()


def test_an_action_outside_the_catalog_is_denied():
    decision = engine.evaluate(
        _incident(), _plan(action="delete_namespace"), granted_verbs=FULL_RBAC
    )
    assert decision["allowed"] is False
    assert any("catalog" in v.lower() for v in decision["violations"])


# --- namespace_policy -----------------------------------------------------

def test_a_target_namespace_outside_the_allowlist_is_denied():
    decision = engine.evaluate(
        _incident(namespace="kube-system"), _plan(), granted_verbs=FULL_RBAC
    )
    assert decision["allowed"] is False
    assert any("namespace" in v.lower() for v in decision["violations"])


# --- scope_policy -----------------------------------------------------

def test_a_target_that_does_not_match_the_incidents_own_scope_is_denied():
    """The plan targets a workload this incident was never about --
    exactly the mistake a rate-limited automated system must not be
    able to make even once."""
    decision = engine.evaluate(
        _incident(deployment="checkout"), _plan(target="payment"), granted_verbs=FULL_RBAC
    )
    assert decision["allowed"] is False
    assert any("scope" in v.lower() for v in decision["violations"])


def test_a_plan_with_no_target_is_denied():
    decision = engine.evaluate(
        _incident(), {**_plan(), "target": None}, granted_verbs=FULL_RBAC
    )
    assert decision["allowed"] is False


# --- parameter_bounds -----------------------------------------------------

def test_scale_replicas_within_bounds_is_allowed():
    decision = engine.evaluate(
        _incident(),
        _plan(
            action="scale_replicas",
            parameters={"current_replicas": 2, "target_replicas": 3},
        ),
        granted_verbs=FULL_RBAC,
    )
    assert decision["allowed"] is True


def test_scale_replicas_above_the_catalog_ceiling_is_denied():
    decision = engine.evaluate(
        _incident(),
        _plan(
            action="scale_replicas",
            parameters={"current_replicas": MAX_REPLICAS, "target_replicas": MAX_REPLICAS + 5},
        ),
        granted_verbs=FULL_RBAC,
    )
    assert decision["allowed"] is False
    assert any("bound" in v.lower() or "cap" in v.lower() for v in decision["violations"])


def test_scale_replicas_that_scales_down_is_denied():
    """A remediation is not the place to also be removing capacity --
    the Planner never proposes this, but the Policy Engine does not
    trust the Planner either."""
    decision = engine.evaluate(
        _incident(),
        _plan(
            action="scale_replicas",
            parameters={"current_replicas": 4, "target_replicas": 2},
        ),
        granted_verbs=FULL_RBAC,
    )
    assert decision["allowed"] is False


def test_scale_replicas_missing_a_required_parameter_is_denied():
    decision = engine.evaluate(
        _incident(),
        _plan(action="scale_replicas", parameters={"current_replicas": 2}),
        granted_verbs=FULL_RBAC,
    )
    assert decision["allowed"] is False
    assert any("parameter" in v.lower() for v in decision["violations"])


# --- rate_limit -----------------------------------------------------

def test_repeated_attempts_past_the_limit_are_denied():
    """Guards against a flapping incident triggering an automated
    restart loop -- the exact failure mode human on-call escalation
    policies exist to prevent."""
    decision = engine.evaluate(
        _incident(), _plan(), granted_verbs=FULL_RBAC, recent_attempts=engine.RATE_LIMIT
    )
    assert decision["allowed"] is False
    assert any("rate" in v.lower() or "limit" in v.lower() for v in decision["violations"])


def test_attempts_under_the_limit_are_not_denied_on_that_basis():
    decision = engine.evaluate(
        _incident(), _plan(), granted_verbs=FULL_RBAC, recent_attempts=engine.RATE_LIMIT - 1
    )
    assert decision["allowed"] is True


# --- rbac_validation -----------------------------------------------------

def test_a_service_account_missing_a_required_verb_is_denied():
    decision = engine.evaluate(_incident(), _plan(action="restart_pod"), granted_verbs={})
    assert decision["allowed"] is False
    assert any("rbac" in v.lower() or "permission" in v.lower() for v in decision["violations"])


# --- failing closed on ambiguity -----------------------------------------------------

def test_an_evaluator_that_raises_denies_rather_than_propagating():
    """A policy engine that raises past the caller becomes a 500 that
    might get retried past the check entirely. It must resolve to a
    denial the caller can render, never an exception the caller has
    to remember to catch."""

    def _boom(_incident, _plan):
        raise RuntimeError("boom")

    decision = engine.evaluate(
        _incident(), _plan(), granted_verbs=FULL_RBAC, extra_checks=[_boom]
    )
    assert decision["allowed"] is False
    assert any("policy check failed" in v.lower() for v in decision["violations"])


# --- shape -----------------------------------------------------

def test_an_allowed_decision_still_requires_human_approval():
    """No autonomous execution in v1 -- there is no path through this
    engine that skips the human."""
    decision = engine.evaluate(_incident(), _plan(), granted_verbs=FULL_RBAC)
    assert decision["allowed"] is True
    assert decision["requires_approval"] is True


def test_risk_level_is_carried_through_from_the_plan():
    decision = engine.evaluate(
        _incident(), _plan(action="rollback_deployment", risk_level="MEDIUM"), granted_verbs=FULL_RBAC
    )
    assert decision["risk_level"] == "MEDIUM"


def test_a_denied_plan_still_reports_every_violation_not_just_the_first():
    decision = engine.evaluate(
        _incident(namespace="kube-system"),
        _plan(action="delete_namespace"),
        granted_verbs={},
    )
    assert len(decision["violations"]) >= 2
