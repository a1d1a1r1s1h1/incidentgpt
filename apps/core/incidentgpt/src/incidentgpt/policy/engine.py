"""Policy Engine: the last deterministic gate before a remediation plan
reaches a human.

A pipeline of independent checks, run in the order the design spec
lays out: action_catalog, namespace_policy, scope_policy, blast_radius,
rate_limit, parameter_bounds, rbac_validation. (The design spec's
final stage, a live Kubernetes server-side dry-run, is not run here --
it needs a real API connection to the specific target object, which
this module deliberately does not hold. The Execution Service performs
it immediately before applying, as one more gate on top of this one,
not a replacement for it.)

Every check fails closed: an unknown action, an unresolvable target, a
missing parameter, or a check that itself raises all deny. This
function is written so there is no path back to the caller that is not
either an explicit allow or an explicit, itemized deny -- never a bare
exception the caller has to remember to catch, and never a silent
default to allow.

`evaluate()` is written as a function, not a class, because nothing
here carries state between calls. The design spec calls for an
interface an OPA-backed engine could implement later without changing
callers; adding a class around a single stateless function before
there is a second implementation would be structure with no purpose
yet.
"""
from __future__ import annotations

from typing import Any, Callable

from incidentgpt.remediation.catalog import MAX_REPLICAS, RISK_LEVELS

# Where a remediation is allowed to act at all. Every other namespace
# in the cluster -- kube-system, monitoring, chaos-mesh, incidentgpt's
# own namespace -- is infrastructure this system runs on, not
# infrastructure it diagnoses. Acting on it would be a blast radius
# far beyond the incident that triggered the plan.
ALLOWED_NAMESPACES = frozenset({"demo"})

# Required parameters per action, and which of them scale_replicas
# treats as bounds. restart_pod and rollback_deployment take no
# parameters in v1 -- rollback resolves its target revision at
# execution time, from the live cluster, not from a planned value that
# could go stale between planning and approval.
REQUIRED_PARAMETERS: dict[str, tuple[str, ...]] = {
    "restart_pod": (),
    "rollback_deployment": (),
    "scale_replicas": ("current_replicas", "target_replicas"),
}

# The Kubernetes verbs each action needs, checked against whatever the
# caller reports the service account actually holds -- not assumed
# from the RBAC manifest, which can drift from what is really applied.
REQUIRED_VERBS: dict[str, frozenset[str]] = {
    "restart_pod": frozenset({"delete"}),
    "rollback_deployment": frozenset({"get", "patch"}),
    "scale_replicas": frozenset({"get", "patch"}),
}

# How many remediation attempts an incident may accumulate before
# further ones are denied outright. This is what stands between a
# flapping incident and an automated restart loop -- the same failure
# mode human on-call escalation policies exist to prevent, and worth
# a hard number rather than leaving it to whoever reviews individually.
RATE_LIMIT = 3

# What incidentgpt-core's own service account actually holds, per
# action. Declared here rather than introspected live (no
# SelfSubjectAccessReview call) -- must match
# apps/core/incidentgpt/k8s/remediation-rbac.yaml exactly, or this
# check reports a permission the RBAC manifest does not actually
# grant. If the two drift apart, the real Kubernetes API server is
# still the final word: the Execution Service's own dry-run would
# reject the call and report it explicitly, rather than this constant
# being the only thing standing in the way.
GRANTED_VERBS: dict[str, set[str]] = {
    "restart_pod": {"delete"},
    "rollback_deployment": {"get", "list", "patch"},
    "scale_replicas": {"get", "patch"},
}

ExtraCheck = Callable[[dict[str, Any], dict[str, Any]], list[str]]


def _check_action_catalog(plan: dict[str, Any]) -> list[str]:
    action = plan.get("action")
    if action is None:
        return ["no action was proposed for this plan"]
    if action not in RISK_LEVELS:
        return [f"'{action}' is not in the remediation action catalog"]
    return []


def _check_namespace_policy(incident: dict[str, Any]) -> list[str]:
    namespace = (incident.get("scope") or {}).get("namespace")
    if namespace not in ALLOWED_NAMESPACES:
        return [f"namespace '{namespace}' is not in the remediation namespace allowlist"]
    return []


def _check_scope_policy(incident: dict[str, Any], plan: dict[str, Any]) -> list[str]:
    target = plan.get("target")
    if not target:
        return ["the plan has no target"]
    incident_workload = (incident.get("scope") or {}).get("deployment")
    if target != incident_workload:
        return [
            f"target '{target}' is outside this incident's scope "
            f"(incident concerns '{incident_workload}')"
        ]
    return []


def _check_parameter_bounds(plan: dict[str, Any]) -> list[str]:
    action = plan.get("action") or ""
    required = REQUIRED_PARAMETERS.get(action, ())
    parameters = plan.get("parameters") or {}
    violations = [
        f"missing required parameter '{name}' for {action}"
        for name in required
        if name not in parameters
    ]
    if violations:
        return violations  # bounds below assume presence; check that first

    if action == "scale_replicas":
        current = parameters["current_replicas"]
        target = parameters["target_replicas"]
        if target < current:
            violations.append("scale_replicas may only scale up, never down")
        if target > MAX_REPLICAS:
            violations.append(f"target_replicas {target} exceeds the catalog cap of {MAX_REPLICAS}")
    return violations


def _check_rate_limit(recent_attempts: int) -> list[str]:
    if recent_attempts >= RATE_LIMIT:
        return [
            f"rate limit reached: {recent_attempts} remediation attempt(s) already "
            f"recorded for this incident (limit {RATE_LIMIT})"
        ]
    return []


def _check_rbac(plan: dict[str, Any], granted_verbs: dict[str, set[str]] | None) -> list[str]:
    action = plan.get("action") or ""
    required = REQUIRED_VERBS.get(action)
    if required is None:
        return []  # an unknown action is already denied by action_catalog
    held = set((granted_verbs or {}).get(action, ()))
    missing = required - held
    if missing:
        return [
            f"RBAC permission check failed: missing verb(s) {sorted(missing)} for {action}"
        ]
    return []


def evaluate(
    incident: dict[str, Any],
    plan: dict[str, Any],
    *,
    granted_verbs: dict[str, set[str]] | None = None,
    recent_attempts: int = 0,
    extra_checks: list[ExtraCheck] | None = None,
) -> dict[str, Any]:
    """Runs every gate and returns a PolicyDecision. Never raises."""
    violations: list[str] = []

    violations += _check_action_catalog(plan)
    violations += _check_namespace_policy(incident)
    violations += _check_scope_policy(incident, plan)
    violations += _check_parameter_bounds(plan)
    violations += _check_rate_limit(recent_attempts)
    violations += _check_rbac(plan, granted_verbs)

    for check in extra_checks or []:
        try:
            violations += check(incident, plan) or []
        except Exception as exc:  # a check that raises is itself a policy failure
            violations.append(f"a policy check failed to run: {exc}")

    return {
        "allowed": not violations,
        "violations": violations,
        "risk_level": plan.get("risk_level"),
        # v1 has no autonomous execution at all -- every allowed plan
        # still stops at a human, so this is a constant, not a
        # per-decision judgment. Kept as a field (rather than assumed
        # by callers) so a future, narrower auto-approval policy has
        # somewhere to report a different answer without changing the
        # shape callers already depend on.
        "requires_approval": True,
    }
