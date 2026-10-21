"""The console's investigation page and shadow reasoning (ADR-007).

The two retrieval/LLM stages light up from a shadow result, say they are shadow, and the wire from
the LLM into the diagnosis stays dark -- the diagnosis on the page is the rules', and the page must
never draw it as the LLM's.
"""
import datetime
import re

from incidentgpt import pipeline
from incidentgpt.api import ui
from incidentgpt.detector import repository
from incidentgpt.reasoning import repository as reasoning_repository
from incidentgpt.remediation import repository as remediation_repository

NOTE = "shadow - not used for the diagnosis"

INCIDENT = {
    "incident_id": "abc-123",
    "fingerprint": "demo:payment:memory_exhaustion:29818005",
    "status": "open",
    "detected_at": datetime.datetime(2026, 10, 21, 20, 0, tzinfo=datetime.UTC),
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
    "evidence_pointers": {"trace_ids": ["t1"], "k8s_event_ids": [1], "pods": ["payment-abc"]},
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
                "signals": [{"name": "oom_killed", "activation": 1.0, "contribution": 0.45}],
            },
            {"category": "cpu_throttling", "hypothesis_score": 0.1, "signals": []},
        ],
    },
    "remediation_plan": {"action": "restart_pod", "target": "payment"},
    "remediation_outcome": None,
}

SHADOW = {
    "event_id": 3,
    "payload": {
        "mode": "shadow",
        "result": {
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
        },
    },
}


def _wires(shadow):
    """{(source, target): "live" | ""} for every connector the console draws."""
    graph = pipeline.build_graph(INCIDENT, shadow=shadow)
    nodes = {node["id"]: node for node in graph["nodes"]}
    classes = re.findall(r"<path class='(live)?'", ui._wire(nodes, graph["edges"]))
    assert len(classes) == len(graph["edges"])
    return dict(zip(graph["edges"], classes, strict=True))


def test_the_llm_is_not_wired_into_the_diagnosis():
    wires = _wires(SHADOW)
    assert wires[("llm_reasoning", "diagnosis")] == ""
    # Within the shadow branch, evidence did flow: hypotheses and runbooks into the LLM.
    assert wires[("hypotheses", "rag")] == "live"
    assert wires[("hypotheses", "llm_reasoning")] == "live"
    assert wires[("rag", "llm_reasoning")] == "live"
    # And the rules' own path is unchanged.
    assert wires[("correlation", "hypotheses")] == "live"
    assert wires[("diagnosis", "remediation_plan")] == "live"


def test_without_a_shadow_result_nothing_flows_through_retrieval_or_the_llm():
    wires = _wires(None)
    through_the_llm = (
        ("hypotheses", "rag"),
        ("hypotheses", "llm_reasoning"),
        ("rag", "llm_reasoning"),
        ("llm_reasoning", "diagnosis"),
    )
    for edge in through_the_llm:
        assert wires[edge] == "", edge


class _Connection:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _page(monkeypatch, shadow):
    monkeypatch.setattr(ui.db, "get_connection", lambda: _Connection())
    monkeypatch.setattr(repository, "get_incident", lambda conn, incident_id: INCIDENT)
    monkeypatch.setattr(remediation_repository, "count_remediation_attempts", lambda conn, incident_id: 0)
    monkeypatch.setattr(reasoning_repository, "latest_shadow", lambda conn, incident_id: shadow)
    return ui.investigation_workspace("abc-123").body.decode("utf-8")


def test_the_workspace_page_shows_the_shadow_stages_labelled(monkeypatch):
    html = _page(monkeypatch, SHADOW)
    assert NOTE in html
    assert "selected memory_exhaustion (0.85)" in html
    assert "2 runbook chunks" in html
    assert "ollama:qwen2.5:7b-instruct" in html
    # The diagnosis card still says it is the rules'.
    assert "rules only - no LLM involved" in html


def test_the_workspace_page_without_a_shadow_result_still_says_not_enabled(monkeypatch):
    html = _page(monkeypatch, None)
    assert NOTE not in html
    assert "LLM reasoning not enabled" in html
