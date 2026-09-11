"""The incident pipeline as a graph, for the investigation workspace.

Shows the whole pipeline rather than only the parts that are built,
because the useful question is where *this* incident got to. That makes
the status vocabulary load-bearing:

    complete     ran, and produced something
    empty        ran, and produced nothing
    pending      has not run yet, but will
    abstained    ran, and declined to conclude
    unavailable  does not exist yet

Collapsing any of those would let the picture assert work that never
happened. An LLM node showing a confidence it never computed, or a
remediation node that looks about to fire when Phase 12 is unbuilt,
would both be lies told in a diagram -- harder to catch than one told in
a sentence, because a diagram gets skimmed.
"""
from __future__ import annotations

from typing import Any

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

# Built, unit-tested, and deliberately not wired into the live pipeline:
# no credentials, and no spend authorised. Calling these "pending" would
# say they are coming next.
NOT_WIRED = {
    "rag": "retrieval built, not wired into the live pipeline",
    "llm_reasoning": "LLM reasoning not enabled - no confidence computed",
}
NOT_BUILT = ("remediation_plan", "policy_check", "approval", "execute", "verify")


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


def build_graph(incident: dict[str, Any]) -> dict[str, Any]:
    """Nodes and edges for one incident, each carrying its real state."""
    scope = incident.get("scope") or {}
    summary = incident.get("evidence_summary") or {}
    pointers = incident.get("evidence_pointers") or {}
    correlation = incident.get("correlation_result") or {}
    ticks = incident.get("enrichment_ticks") or 0

    has_context = bool(summary)
    has_correlation = bool(correlation)
    top = correlation.get("top_category")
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

    if not has_correlation:
        detail["diagnosis"] = {"status": "pending", "lines": ["no conclusion yet"]}
    elif top:
        detail["diagnosis"] = {
            "status": "complete",
            "lines": [
                top,
                f"score {float(correlation.get('top_score') or 0):.4f}",
                "rules only - no LLM involved",
            ],
        }
    else:
        # An abstention is its own outcome. Rendering it as a failed
        # diagnosis, or as the top-ranked guess, would each misreport the
        # one decision the threshold exists to make.
        detail["diagnosis"] = {
            "status": "abstained",
            "lines": [
                "abstained - evidence below threshold",
                f"top score {float(correlation.get('top_score') or 0):.4f}",
            ],
        }

    for node_id, reason in NOT_WIRED.items():
        detail[node_id] = {"status": "unavailable", "lines": [reason]}
    for node_id in NOT_BUILT:
        detail[node_id] = {"status": "unavailable", "lines": ["not built - Phase 12"]}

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
            if node["status"] in {"complete", "abstained"}
        ),
        nodes[0]["id"],
    )
    for node in nodes:
        node["current"] = node["id"] == current_id

    return {"nodes": nodes, "edges": list(EDGES)}
