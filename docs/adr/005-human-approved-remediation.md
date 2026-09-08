# ADR-005: Human-approved remediation only in v1

## Status
Accepted

## Context
IncidentGPT can recommend remediation actions (restart_pod,
rollback_deployment, scale_replicas, cordon_node). Autonomous execution
without human sign-off is possible but introduces significant safety
engineering and risk that isn't required to answer the thesis's
research question.

## Decision
All remediation actions require explicit human approval (identity +
timestamp logged) before execution, gated by a fail-closed Policy
Engine and a Kubernetes server-side dry-run. No auto-retry or
auto-escalation on rejection or failed verification.

## Consequences
- Bounded blast radius: even a hallucinated or wrong remediation plan
  cannot execute without a human seeing the plan, rationale, risk
  level, and dry-run result first.
- Diagnosis accuracy and remediation-recommendation accuracy remain
  separately measurable, since execution never happens without the
  human step in between.
- Full autonomous remediation is deferred to Phase 2, and only for a
  narrow, very-low-risk action subset if pursued at all.
