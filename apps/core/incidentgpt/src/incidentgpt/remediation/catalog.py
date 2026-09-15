"""The v1 remediation action catalog.

Deliberately closed: the Remediation Planner can only select from
this set, and the Policy Engine rejects anything outside it. An LLM
narrowing candidates or deriving parameters (Phase 2+) still cannot
express an action this file does not define -- that boundary is what
keeps every remediation inspectable before it runs, not a prompt
instruction the model could be talked out of.

`cordon_node` from the design spec is not implemented here. It is
higher-risk (blast radius beyond the incident's own service) and
`kind`'s multi-node clusters are containers sharing one host with
limited isolation between "nodes" -- exercising a node-level action
here would not demonstrate realistic behaviour. Documented as a
Phase 2 stretch item in the design spec, not silently dropped.
"""
from __future__ import annotations

RESTART_POD = "restart_pod"
ROLLBACK_DEPLOYMENT = "rollback_deployment"
SCALE_REPLICAS = "scale_replicas"

RISK_LEVELS: dict[str, str] = {
    RESTART_POD: "LOW",
    ROLLBACK_DEPLOYMENT: "MEDIUM",
    SCALE_REPLICAS: "LOW",
}

# A generous but real ceiling. Unbounded scaling is exactly the kind
# of "fix" a rate-limited automated system must not be able to do to
# itself -- the Policy Engine's parameter_bounds check enforces this
# number independently of the Planner, so a bug in one is not the only
# thing standing between an incident and a runaway ReplicaSet.
MAX_REPLICAS = 6
SCALE_STEP = 1
