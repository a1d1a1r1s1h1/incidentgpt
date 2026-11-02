"""The incident pipeline as a graph, for the investigation workspace.

Shows the whole pipeline rather than only the parts that are built,
because the useful question is where *this* incident got to. That makes
the status vocabulary load-bearing:

    complete     ran, and produced something
    empty        ran, and produced nothing
    pending      has not run yet, but will
    abstained    ran, and declined to conclude
    denied       ran, and a policy check refused it
    rejected     ran, and a human declined to approve it
    failed       ran, attempted something, and it did not succeed
    unavailable  does not exist yet

Collapsing any of those would let the picture assert work that never
happened. An LLM node showing a confidence it never computed, or a
remediation node that looks about to fire when it is only a fixed
lookup table's recommendation, would both be lies told in a diagram --
harder to catch than one told in a sentence, because a diagram gets
skimmed.
"""
from __future__ import annotations

from typing import Any

from incidentgpt import diagnosis as effective
from incidentgpt.policy import engine as policy_engine
from incidentgpt.remediation import planner as remediation_planner
from incidentgpt.verification import window as verification_window

# Column, row. The canvas reads these directly, so the layout is
# testable rather than an accident of CSS.
_COLUMN = 260
_ROW = 150


def _xy(column: int, row: float = 0) -> tuple[int, float]:
    return column * _COLUMN, row * _ROW


# id, title, group, (x, y)
STAGES: tuple[tuple[str, str, str, tuple[int, float]], ...] = (
    ("alert_trigger", "Alert Trigger", "detect", _xy(0, 2)),
    ("incident_scope", "Incident Scope", "detect", _xy(1, 2)),
    ("metrics", "Metrics", "telemetry", _xy(2, 0)),
    ("logs", "Logs", "telemetry", _xy(2, 1)),
    ("traces", "Traces", "telemetry", _xy(2, 2)),
    ("k8s_events", "K8s Events", "telemetry", _xy(2, 3)),
    ("deploy_history", "Deployment History", "telemetry", _xy(2, 4)),
    ("context_builder", "Context Builder", "context", _xy(3, 2)),
    ("correlation", "Correlation Engine", "correlate", _xy(4, 2)),
    ("hypotheses", "Hypotheses", "correlate", _xy(5, 2)),
    ("rag", "RAG Retrieval", "reason", _xy(6, 1.0)),
    ("llm_reasoning", "LLM Reasoning", "reason", _xy(7, 2)),
    ("diagnosis", "Diagnosis Output", "reason", _xy(8, 2)),
    ("remediation_plan", "Remediation Plan", "remediate", _xy(9, 2)),
    ("policy_check", "Policy Check", "remediate", _xy(10, 2)),
    ("approval", "Human Approval", "remediate", _xy(11, 2)),
    ("execute", "Execute", "remediate", _xy(12, 2)),
    ("verify", "Verify", "remediate", _xy(13, 2)),
)

TELEMETRY = ("metrics", "logs", "traces", "k8s_events", "deploy_history")

EDGES: tuple[tuple[str, str], ...] = (
    ("alert_trigger", "incident_scope"),
    *[("incident_scope", source) for source in TELEMETRY],
    *[(source, "context_builder") for source in TELEMETRY],
    ("context_builder", "correlation"),
    ("correlation", "hypotheses"),
    ("hypotheses", "rag"),
    ("hypotheses", "llm_reasoning"),
    ("rag", "llm_reasoning"),
    ("llm_reasoning", "diagnosis"),
    ("diagnosis", "remediation_plan"),
    ("remediation_plan", "policy_check"),
    ("policy_check", "approval"),
    ("approval", "execute"),
    ("execute", "verify"),
)

# Built, unit-tested, and deliberately not wired into the live pipeline in
# rules mode (the default, and the kill switch): no credentials, and no
# spend authorised. Calling these "pending" would say they are coming next.
# This is what the nodes say only when the AI is not in charge of the
# diagnosis; in `ai` mode they are wired, and say why an incident has no run
# instead (`diagnosis.no_run`).
NOT_WIRED = {
    "rag": "retrieval built, not wired into the live pipeline",
    "llm_reasoning": "LLM reasoning not enabled - no confidence computed",
}


FEEDS_NOTE = "feeds the diagnosis"
SHADOW_NOTE = "shadow - not the diagnosis"
NOT_IN_CATALOG = "not in the remediation catalog"
AI_ABSTAINED_NO_PLAN = "the AI abstained - nothing to plan"


def _reasoning_nodes(
    shadow: dict[str, Any] | None,
    eff: effective.EffectiveDiagnosis,
    *,
    feeds_diagnosis: bool = False,
) -> dict[str, dict[str, Any]]:
    """RAG Retrieval and LLM Reasoning: the newest shadow result, or why there is none.

    A shadow result is what the LLM said beside the pipeline (ADR-007). It is shown, labelled, and
    it never feeds the diagnosis: both nodes carry `shadow: True`, so the wire from the LLM into
    Diagnosis stays dark. `shadow` is the newest `reasoning_shadow` event row, or None.

    When the AI made the diagnosis (`feeds_diagnosis`, ADR-010) the same result is no longer beside the
    pipeline but in it: the nodes drop the shadow flag and say they feed the diagnosis, so the wire lights.

    With no result, the nodes say why when the AI is in charge (it is still working, or the reason it fell
    back: `effective.no_run`) and "not wired" only in rules mode, where that is true.
    """
    if not shadow:
        reason = effective.no_run(eff)
        if reason is None:
            return {
                node_id: {"status": "unavailable", "lines": [text]}
                for node_id, text in NOT_WIRED.items()
            }
        status, text = reason
        return {node_id: {"status": status, "lines": [text]} for node_id in NOT_WIRED}

    def mapping(value: Any) -> dict[str, Any]:
        # The payload was written by a model run; one field of the wrong type must not take the graph down.
        return value if isinstance(value, dict) else {}

    result = mapping(mapping(shadow.get("payload")).get("result"))
    retrieval = mapping(result.get("retrieval"))
    provider = mapping(result.get("provider"))
    note = FEEDS_NOTE if feeds_diagnosis else SHADOW_NOTE

    if retrieval.get("error"):
        rag: dict[str, Any] = {"status": "failed", "lines": ["retrieval failed", note]}
    elif retrieval.get("enabled"):
        chunk_ids = retrieval.get("chunk_ids")
        chunks = chunk_ids if isinstance(chunk_ids, list) else []
        known = retrieval.get("knowledge_versions")
        versions = ", ".join(str(v) for v in known) if isinstance(known, list) and known else "unversioned"
        rag = {
            "status": "complete" if chunks else "empty",
            "lines": [f"{len(chunks)} runbook chunks", f"knowledge {versions}", note],
        }
    else:
        rag = {"status": "unavailable", "lines": ["no runbook corpus was loaded", note]}

    who = f"{provider.get('name') or '?'}:{provider.get('model') or '?'}"
    confidence = result.get("reasoning_confidence")
    if result.get("decision") == "abstain":
        llm: dict[str, Any] = {"status": "abstained", "lines": ["abstained", who, note]}
    else:
        grounded = mapping(result.get("grounding")).get("grounded")
        if grounded is True:
            grounding = "citations grounded"
        elif grounded is False:
            # The check fails for a fabricated citation, a missing citation, or a required field the
            # model left out: say the check failed, not that the citations were (necessarily) wrong.
            grounding = "grounding check failed"
        else:
            grounding = "grounding not reported"
        score = (
            f" ({confidence:.2f})"
            if isinstance(confidence, (int, float)) and not isinstance(confidence, bool)
            else ""
        )
        llm = {
            "status": "complete",
            "lines": [
                f"selected {result.get('selected_hypothesis') or '-'}{score}",
                grounding,
                who,
                note,
            ],
        }
    if feeds_diagnosis:
        return {"rag": rag, "llm_reasoning": llm}
    return {"rag": {**rag, "shadow": True}, "llm_reasoning": {**llm, "shadow": True}}


def _diagnosis_node(eff: effective.EffectiveDiagnosis, correlation: dict[str, Any]) -> dict[str, Any]:
    """The Diagnosis Output node. In rules mode this is exactly what it always was; when the AI made the
    diagnosis it says so, with the model and its confidence, and a fallback says which rules answered and
    why. An abstention is its own outcome: rendering it as a failed diagnosis, or as the top-ranked
    guess, would each misreport the one decision the threshold exists to make."""
    score = float(correlation.get("top_score") or 0)
    label = [] if eff.label == effective.LABEL_RULES else [eff.label]

    if eff.state == "pending":
        if eff.source == "rules":
            return {"status": "pending", "lines": ["no conclusion yet", *label]}
        return {"status": "pending", "lines": [eff.label]}

    if eff.source == "rules":
        if eff.state == "diagnosed":
            return {
                "status": "complete",
                "lines": [eff.category, f"score {score:.4f}", *(label or ["rules only - no LLM involved"])],
            }
        return {
            "status": "abstained",
            "lines": ["abstained - evidence below threshold", f"top score {score:.4f}", *label],
        }

    who = eff.model or "unknown model"
    if eff.state == "diagnosed":
        confidence = (
            f"confidence {eff.confidence:.2f}" if eff.confidence is not None else "confidence not reported"
        )
        return {"status": "complete", "lines": [eff.category, confidence, f"{eff.label} - {who}"]}
    if eff.state == "proposed":
        return {
            "status": "complete",
            "lines": [f"proposed: {eff.proposed_cause}", NOT_IN_CATALOG, eff.label],
        }
    return {"status": "abstained", "lines": [eff.label, who]}


def _failure_family(fingerprint: str | None) -> str:
    parts = (fingerprint or "").split(":")
    return parts[2] if len(parts) > 2 else "unknown"


def _count_status(count: int) -> str:
    """`empty` rather than `complete` for a source that returned nothing.

    The query ran either way, but "complete" beside a zero reads as
    "nothing was wrong there", and those are not the same claim.
    """
    return "complete" if count else "empty"


def _telemetry_nodes(pointers: dict[str, Any], reached: bool) -> dict[str, dict[str, Any]]:
    traces = len(pointers.get("trace_ids") or [])
    events = len(pointers.get("k8s_event_ids") or [])
    queries = len(pointers.get("prometheus_queries") or {})
    pods = len(pointers.get("pods") or [])
    has_logs = bool(pointers.get("loki_query"))

    if not reached:
        return {
            source: {"status": "pending", "lines": ["waiting for context build"]}
            for source in TELEMETRY
        }

    return {
        "metrics": {
            "status": _count_status(queries),
            "lines": [f"{queries} Prometheus queries", f"{pods} pods in scope"],
        },
        "logs": {
            "status": "complete" if has_logs else "empty",
            "lines": [
                "Loki range query" if has_logs else "no log query recorded",
                f"{pods} pods in scope",
            ],
        },
        "traces": {
            "status": _count_status(traces),
            "lines": [f"{traces} traces sampled", "baseline + incident halves"],
        },
        "k8s_events": {
            "status": _count_status(events),
            "lines": [f"{events} resource rows", "pod status + warnings"],
        },
        "deploy_history": {
            "status": _count_status(events),
            "lines": ["Deployment + ReplicaSet rows", "incl. pre-window baseline"],
        },
    }


def _remediation_nodes(
    scope: dict[str, Any],
    summary: dict[str, Any],
    top_category: str | None,
    remediation_outcome: dict[str, Any] | None,
    recent_attempts: int,
    *,
    no_plan_reason: str | None = None,
) -> dict[str, dict[str, Any]]:
    """The five Phase 12 stages, each a real function of the incident's
    own state rather than a stub. remediation_plan and policy_check are
    always recomputed here (cheap, pure, and never stale); approval,
    execute and verify can only reflect what remediation_outcome
    actually records, since those are facts about what a human and the
    cluster did, not something this function could compute itself."""
    plan = remediation_planner.plan_remediation(top_category, scope, summary)

    if plan.get("action") is None:
        if top_category is None and no_plan_reason:
            # The AI abstained, or proposed a cause the catalogue has no entry for: say which, rather
            # than "waiting", which would promise a plan that is not coming.
            remediation_plan = {"status": "abstained", "lines": [no_plan_reason]}
        elif top_category is None:
            remediation_plan = {"status": "pending", "lines": ["waiting for a diagnosis"]}
        else:
            remediation_plan = {
                "status": "abstained",
                "lines": [plan.get("no_action_reason") or "no automated action for this category"],
            }
        policy_check = {"status": "pending", "lines": ["nothing to check yet"]}
    else:
        remediation_plan = {
            "status": "complete",
            "lines": [f"{plan['action']} -> {plan.get('target') or '?'}", f"risk {plan['risk_level']}"],
        }
        policy_decision = policy_engine.evaluate(
            {"scope": scope},
            plan,
            granted_verbs=policy_engine.GRANTED_VERBS,
            recent_attempts=recent_attempts,
        )
        policy_check = (
            {
                "status": "complete",
                "lines": ["allowed - awaiting human approval", f"risk {policy_decision['risk_level']}"],
            }
            if policy_decision["allowed"]
            else {"status": "denied", "lines": policy_decision["violations"][:3] or ["denied"]}
        )

    outcome = remediation_outcome or {}
    approval = outcome.get("approval")
    if approval is None:
        approval_node = {"status": "pending", "lines": ["awaiting a human decision"]}
    elif approval.get("decision") == "approved":
        approval_node = {"status": "complete", "lines": [f"approved by {approval.get('actor_id') or 'unknown'}"]}
    else:
        approval_node = {"status": "rejected", "lines": [f"rejected by {approval.get('actor_id') or 'unknown'}"]}

    execution = outcome.get("execution")
    if execution is None:
        execute_node = {"status": "pending", "lines": ["nothing approved yet"]}
    elif execution.get("applied"):
        execute_node = {
            "status": "complete",
            "lines": [f"{execution.get('action')} applied to {execution.get('target')}"],
        }
    else:
        execute_node = {"status": "failed", "lines": [execution.get("error") or "execution failed"]}

    verification = outcome.get("verification")
    if verification is None:
        verify_node = {"status": "pending", "lines": _awaiting_verification(execution)}
    elif verification.get("remediation_verified"):
        verify_node = {"status": "complete", "lines": ["trigger signal recovered", "no new critical alerts"]}
    else:
        verify_node = {"status": "failed", "lines": [verification.get("reason") or "not verified"]}

    return {
        "remediation_plan": remediation_plan,
        "policy_check": policy_check,
        "approval": approval_node,
        "execute": execute_node,
        "verify": verify_node,
    }


def _awaiting_verification(execution: dict[str, Any] | None) -> list[str]:
    """What the pending verify stage says: nothing ran yet, or when verification opens."""
    if not execution or not execution.get("applied"):
        return ["nothing executed yet"]
    executed_at = verification_window.executed_at_of(execution)
    if executed_at is None:
        return ["executed; not yet verified"]
    opens = verification_window.opens_at(executed_at, verification_window.min_window_seconds())
    return [
        f"executed {verification_window.clock(executed_at)}",
        f"verification opens {verification_window.clock(opens)}",
    ]


def remediation_stages(
    incident: dict[str, Any], *, recent_attempts: int = 0, mode: str | None = None
) -> dict[str, dict[str, Any]]:
    """The five remediation stages for one incident, as `build_graph` shows them.

    The read-only API reports exactly these (status and lines), so the console's
    graph and /api/v1 cannot disagree about what was planned, allowed, approved,
    executed or verified. Keys: remediation_plan, policy_check, approval,
    execute, verify. Nothing here can approve or run anything.
    """
    eff = effective.from_incident(incident, mode=mode)
    no_plan_reason = None
    if eff.state == "proposed":
        no_plan_reason = NOT_IN_CATALOG
    elif eff.source == "ai" and eff.state == "abstained":
        no_plan_reason = AI_ABSTAINED_NO_PLAN
    return _remediation_nodes(
        incident.get("scope") or {},
        incident.get("evidence_summary") or {},
        eff.category,
        incident.get("remediation_outcome"),
        recent_attempts,
        no_plan_reason=no_plan_reason,
    )


def build_graph(
    incident: dict[str, Any],
    *,
    recent_attempts: int = 0,
    shadow: dict[str, Any] | None = None,
    mode: str | None = None,
) -> dict[str, Any]:
    """Nodes and edges for one incident, each carrying its real state.

    `recent_attempts` is the one piece of state this function cannot
    derive from `incident` alone -- how many times remediation has
    already been executed for it -- so the caller (which holds the
    database connection) supplies it. So is `shadow`, the newest
    `reasoning_shadow` event row for the incident, if there is one."""
    scope = incident.get("scope") or {}
    summary = incident.get("evidence_summary") or {}
    pointers = incident.get("evidence_pointers") or {}
    correlation = incident.get("correlation_result") or {}
    ticks = incident.get("enrichment_ticks") or 0

    has_context = bool(summary)
    has_correlation = bool(correlation)
    eff = effective.from_incident(incident, mode=mode)
    hypotheses = correlation.get("hypotheses") or []

    detail: dict[str, dict[str, Any]] = {
        "alert_trigger": {
            "status": "complete",
            "lines": [
                _failure_family(incident.get("fingerprint")),
                str(incident.get("fingerprint") or ""),
            ],
        },
        "incident_scope": {
            "status": "complete" if scope else "pending",
            "lines": (
                [
                    f"pod {scope.get('pod')}",
                    f"node {scope.get('node') or '-'}",
                    "upstream: " + (", ".join(scope.get("upstream_services") or []) or "none"),
                    "downstream: "
                    + (", ".join(scope.get("downstream_services") or []) or "none"),
                ]
                if scope
                else ["not yet resolved"]
            ),
        },
        "context_builder": {
            "status": "complete" if has_context else "pending",
            "lines": (
                [f"{len(summary)} features extracted", f"{ticks} enrichment ticks"]
                if has_context
                else ["waiting for telemetry"]
            ),
        },
        "correlation": {
            "status": "complete" if has_correlation else "pending",
            "lines": (
                [
                    f"{len(hypotheses)} categories scored",
                    f"pipeline v{correlation.get('correlation_version') or '-'}",
                    f"threshold {correlation.get('abstain_threshold')}",
                ]
                if has_correlation
                else ["waiting for evidence"]
            ),
        },
        "hypotheses": {
            "status": "complete" if hypotheses else "pending",
            "lines": (
                [
                    f"{item['category']} {float(item.get('hypothesis_score') or 0):.2f}"
                    for item in hypotheses[:4]
                ]
                if hypotheses
                else ["nothing ranked yet"]
            ),
        },
    }

    detail.update(_telemetry_nodes(pointers, has_context))

    detail["diagnosis"] = _diagnosis_node(eff, correlation)

    detail.update(
        _reasoning_nodes(shadow, eff, feeds_diagnosis=eff.source == "ai" and eff.state != "pending")
    )
    detail.update(remediation_stages(incident, recent_attempts=recent_attempts, mode=mode))

    nodes = []
    for node_id, title, group, (x, y) in STAGES:
        nodes.append(
            {
                "id": node_id,
                "title": title,
                "group": group,
                "x": x,
                "y": y,
                **detail.get(node_id, {"status": "pending", "lines": []}),
            }
        )

    # The furthest stage that actually produced something -- where a
    # responder's attention belongs.
    current_id = next(
        (
            node["id"]
            for node in reversed(nodes)
            if node["status"] in {"complete", "abstained"} and not node.get("shadow")
        ),
        nodes[0]["id"],
    )
    for node in nodes:
        node["current"] = node["id"] == current_id

    return {"nodes": nodes, "edges": list(EDGES)}
