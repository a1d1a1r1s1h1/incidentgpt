"""The read-only JSON API (/api/v1): incidents, their detail, their events.

The router is exercised against fake repository functions returning rows
shaped exactly like the real ones (the detail fixture is a real incident
from the local cluster), so these tests cover the mapping, the
semantics -- active vs past vs aged-out, abstention -- and the
authentication, without a database. How the SQL behaves against real
Postgres is checked live.
"""
import datetime
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from incidentgpt import pipeline
from incidentgpt.api.v1 import openapi
from incidentgpt.api.v1 import router as v1
from incidentgpt.detector import repository
from incidentgpt.memory import recall
from incidentgpt.policy import engine as policy_engine
from incidentgpt.reasoning import repository as reasoning_repository
from incidentgpt.remediation import repository as remediation_repository
from test_diagnosis import ai_record, fallback

UTC = datetime.UTC
NOW = datetime.datetime(2026, 10, 15, 20, 0, 0, tzinfo=UTC)
TOKEN = "t" * 40
AUTH = {"Authorization": f"Bearer {TOKEN}"}


def ago(minutes: float) -> datetime.datetime:
    return NOW - datetime.timedelta(minutes=minutes)


def row(
    n: int,
    *,
    minutes_ago: float = 5,
    workload: str = "payment",
    family: str = "memory_exhaustion",
    status: str = "open",
    decision: str | None = "candidate",
    category: str | None = "memory_exhaustion",
    score: str | None = "0.6941",
    ticks: int = 4,
    plan: dict | None = None,
) -> dict:
    """A row as detector.repository.list_incidents returns it."""
    return {
        "incident_id": uuid.UUID(int=n),
        "fingerprint": f"demo:{workload}-569747db9f-4ljvz:{family}:{29868000 + n}",
        "status": status,
        "detected_at": ago(minutes_ago),
        "enrichment_ticks": ticks,
        "workload": workload,
        "diagnosis": category,
        "top_score": score,
        "decision": decision,
        "pipeline_version": "1.2",
        "remediation_plan": plan,
    }


# A real incident, as detector.repository.get_incident returns it (the
# 15 Oct rehearsal run on the local cluster; hypotheses trimmed to two).
REAL_INCIDENT = {
    "incident_id": uuid.UUID("f40186c7-b18a-44cc-a23d-e1df155be8a3"),
    "fingerprint": "demo:payment-569747db9f-4ljvz:memory_exhaustion:29868221",
    "status": "open",
    "detected_at": datetime.datetime(2026, 10, 15, 19, 41, 59, 208326, tzinfo=UTC),
    "enrichment_ticks": 4,
    "scope": {
        "pod": "payment-569747db9f-4ljvz",
        "node": "incidentgpt-worker",
        "services": ["payment"],
        "namespace": "demo",
        "deployment": "payment",
        "replicaset": "payment-569747db9f",
        "upstream_services": ["checkout"],
        "downstream_services": [],
    },
    "evidence_summary": {
        "restart_delta": {
            "value": 1,
            "detail": {"max": 16, "min": 15},
            "evidence_refs": ["k8s_resource_event:2505", "k8s_resource_event:2508"],
        },
        "oom_killed_count": {"value": 1, "evidence_refs": ["k8s_resource_event:2508"]},
        "memory_peak_ratio": {"value": 0.83233642578125, "evidence_refs": ["prometheus:memory_ratio"]},
        "cpu_throttled_pct": {"value": 0.6648657266883062, "evidence_refs": ["prometheus:cpu_throttled_pct"]},
        "error_rate_delta": {
            "value": None,
            "detail": {"baseline_errors": 0, "incident_errors": 0},
            "evidence_refs": [],
        },
        "downstream_error_origin": {
            "value": 1.0,
            "detail": {"erroring_traces": 5, "downstream_origin": 5},
            "evidence_refs": ["tempo:6ce90b0b8d2f921bbdee0bc04120beab"],
        },
        "p99_latency_delta": {"value": 0.19362883361543126, "evidence_refs": []},
    },
    "correlation_result": {
        "decision": "candidate",
        "top_score": 0.6941,
        "top_category": "memory_exhaustion",
        "abstain_threshold": 0.35,
        "correlation_version": "1.2",
        "hypotheses": [
            {
                "category": "memory_exhaustion",
                "hypothesis_score": 0.6941,
                "signals": [
                    {"name": "oom_killed", "activation": 1.0, "contribution": 0.45},
                    {"name": "memory_pressure", "activation": 0.4117, "contribution": 0.1441},
                ],
                "supporting_evidence_refs": ["k8s_resource_event:2508", "prometheus:memory_ratio"],
            },
            {
                "category": "dependency_outage",
                "hypothesis_score": 0.45,
                "signals": [{"name": "downstream_errors_dominate", "activation": 1.0, "contribution": 0.45}],
                "supporting_evidence_refs": ["tempo:6ce90b0b8d2f921bbdee0bc04120beab"],
            },
        ],
    },
    "evidence_pointers": {
        "pods": ["checkout-5ddddb6955-522f5", "payment-569747db9f-4ljvz"],
        "window": {"start": "2026-10-15T19:31:59.208326+00:00", "end": "2026-10-15T19:44:01.380583+00:00"},
        "trace_ids": ["31e096ded7a3208b9b82870b97a4c59", "1f48a7fa9c91b6630bc90ed3c650260f"],
    },
    "evidence_snapshot_id": "EVT-f40186c7-b18a-44cc-a23d-e1df155be8a3-v1",
    "snapshot_hash": "acf32fe8bd6750500ece3088895d101eaf7df3f5128090cf3f908b8cba729ece",
    "diagnosis": None,
    "remediation_plan": {"action": "restart_pod", "target": "payment"},
    "remediation_outcome": None,
}


class Fake:
    """Stands in for the repository; records every call."""

    def __init__(self):
        self.rows: list[dict] = []
        self.incidents: dict[str, dict] = {}
        self.events: dict[str, list[dict]] = {}
        self.attempts: dict[str, int] = {}
        self.shadows: dict[str, dict] = {}
        self.calls: list[tuple] = []

    def list_incidents(self, conn, limit=100):
        self.calls.append(("list_incidents", limit))
        return self.rows[:limit]

    def list_incident_signals(self, conn):
        # Every row, unbounded: the counts must not depend on how much a request reads.
        self.calls.append(("list_incident_signals",))
        return list(self.rows)

    def get_incident(self, conn, incident_id):
        self.calls.append(("get_incident", str(incident_id)))
        return self.incidents.get(str(incident_id))

    def count_remediation_attempts(self, conn, incident_id):
        self.calls.append(("count_remediation_attempts", str(incident_id)))
        return self.attempts.get(str(incident_id), 0)

    def latest_shadow(self, conn, incident_id):
        self.calls.append(("latest_shadow", str(incident_id)))
        return self.shadows.get(str(incident_id))

    def incident_exists(self, conn, incident_id):
        self.calls.append(("incident_exists", str(incident_id)))
        return str(incident_id) in self.incidents

    def list_incident_events(self, conn, incident_id, after=0, limit=200):
        self.calls.append(("list_incident_events", str(incident_id), after, limit))
        return [e for e in self.events.get(str(incident_id), []) if e["event_id"] > after][:limit]


@pytest.fixture
def fake(monkeypatch):
    fake = Fake()
    monkeypatch.setattr(repository, "list_incidents", fake.list_incidents)
    monkeypatch.setattr(repository, "list_incident_signals", fake.list_incident_signals)
    monkeypatch.setattr(repository, "get_incident", fake.get_incident)
    monkeypatch.setattr(
        remediation_repository, "count_remediation_attempts", fake.count_remediation_attempts
    )
    monkeypatch.setattr(reasoning_repository, "latest_shadow", fake.latest_shadow)
    monkeypatch.setattr(repository, "incident_exists", fake.incident_exists)
    monkeypatch.setattr(repository, "list_incident_events", fake.list_incident_events)
    return fake


@pytest.fixture
def client(fake, monkeypatch):
    monkeypatch.setenv("INCIDENTGPT_API_TOKENS", f"read:{TOKEN}")
    monkeypatch.setattr(v1, "_now", lambda: NOW)
    app = FastAPI()
    app.include_router(v1.router)
    app.dependency_overrides[v1.db_conn] = lambda: object()
    return TestClient(app)


# --- the list ------------------------------------------------------------


def test_the_list_is_newest_first_with_a_summary_of_each(client, fake):
    fake.rows = [row(1, minutes_ago=20, workload="inventory"), row(2, minutes_ago=3)]
    body = client.get("/api/v1/incidents?dedupe=false", headers=AUTH).json()
    assert [item["incident_id"] for item in body["items"]] == [str(uuid.UUID(int=2)), str(uuid.UUID(int=1))]
    first = body["items"][0]
    assert first["workload"] == "payment"
    assert first["status"] == "open"
    assert first["top_category"] == "memory_exhaustion"
    assert first["top_score"] == pytest.approx(0.6941)
    assert first["decision"] == "candidate"
    assert first["abstained"] is False
    assert first["pipeline_version"] == "1.2"
    assert first["enrichment_ticks"] == 4
    assert first["signal_count"] == 1
    assert body["as_of"].startswith("2026-10-15T20:00:00")


def test_a_recent_open_incident_is_active(client, fake):
    fake.rows = [row(1, minutes_ago=29)]
    item = client.get("/api/v1/incidents", headers=AUTH).json()["items"][0]
    assert item["state"] == "active"
    assert item["aged_out"] is False


def test_an_old_open_incident_is_past_and_aged_out_not_resolved(client, fake):
    # Nothing verified it was fixed; the API must not imply otherwise.
    fake.rows = [row(1, minutes_ago=31, status="open")]
    item = client.get("/api/v1/incidents", headers=AUTH).json()["items"][0]
    assert item["state"] == "past"
    assert item["aged_out"] is True
    assert item["status"] == "open"


def test_a_terminal_status_is_past_but_not_aged_out(client, fake):
    fake.rows = [row(1, minutes_ago=2, status="verified")]
    item = client.get("/api/v1/incidents", headers=AUTH).json()["items"][0]
    assert item["state"] == "past"
    assert item["aged_out"] is False


def test_counts_cover_both_states_whatever_the_filter(client, fake):
    fake.rows = [
        row(1, minutes_ago=2, workload="a"),
        row(2, minutes_ago=3, workload="b"),
        row(3, minutes_ago=90, workload="c"),
    ]
    body = client.get("/api/v1/incidents?state=active", headers=AUTH).json()
    assert body["counts"] == {"active": 2, "past": 1}
    assert len(body["items"]) == 2


def test_counts_are_true_totals_not_the_window_that_was_read(client, fake):
    # 30 incidents on 30 different workloads (so none collapse): 5 active, 25 past. A request
    # for 2 reads a window of only 8 rows, but the totals must still be 30. They used to cover
    # only that window, so they changed with `limit` and capped once the table outgrew it.
    fake.rows = [row(i, minutes_ago=2 + i, workload=f"w{i}") for i in range(1, 6)] + [
        row(i, minutes_ago=60 + i, workload=f"w{i}") for i in range(6, 31)
    ]
    small = client.get("/api/v1/incidents?limit=2", headers=AUTH).json()
    large = client.get("/api/v1/incidents?limit=200", headers=AUTH).json()
    assert small["counts"] == large["counts"] == {"active": 5, "past": 25}
    assert len(small["items"]) == 2
    assert ("list_incident_signals",) in fake.calls


def test_counts_deduplicate_across_the_whole_table_as_the_cards_do(client, fake):
    # One fault reported three times inside the window is one incident in the counts too, even
    # when the request reads only part of the table; with dedupe off every signal counts.
    fake.rows = [row(1, minutes_ago=4), row(2, minutes_ago=5), row(3, minutes_ago=6)] + [
        row(i, minutes_ago=100 + i, workload=f"w{i}") for i in range(4, 12)
    ]
    collapsed = client.get("/api/v1/incidents?limit=1", headers=AUTH).json()["counts"]
    every_signal = client.get("/api/v1/incidents?limit=1&dedupe=false", headers=AUTH).json()["counts"]
    assert collapsed == {"active": 1, "past": 8}
    assert every_signal == {"active": 3, "past": 8}


class _Cursor:
    def __init__(self, rows):
        self.rows = rows
        self.executed = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=()):
        self.executed.append((" ".join(sql.split()), tuple(params)))

    def fetchall(self):
        return self.rows


class _Conn:
    def __init__(self, rows):
        self.cursor_obj = _Cursor(rows)

    def cursor(self, row_factory=None):
        return self.cursor_obj


def test_the_counting_query_reads_every_incident_but_only_the_columns_it_needs():
    conn = _Conn([{"incident_id": 1}])
    assert repository.list_incident_signals(conn) == [{"incident_id": 1}]
    ((sql, params),) = conn.cursor_obj.executed
    assert "LIMIT" not in sql.upper()
    assert params == ()
    assert "ORDER BY detected_at DESC" in sql
    for column in ("incident_id", "fingerprint", "status", "detected_at", "workload", "top_score"):
        assert column in sql
    # The heavy JSON columns stay out: there is no limit on this query.
    assert "remediation_plan" not in sql
    assert "evidence_summary" not in sql


def test_the_past_filter(client, fake):
    fake.rows = [row(1, minutes_ago=2, workload="a"), row(3, minutes_ago=90, workload="c")]
    items = client.get("/api/v1/incidents?state=past", headers=AUTH).json()["items"]
    assert [i["workload"] for i in items] == ["c"]


def test_an_unknown_state_filter_is_rejected(client):
    assert client.get("/api/v1/incidents?state=resolved", headers=AUTH).status_code == 422


def test_an_abstention_is_reported_as_an_abstention(client, fake):
    fake.rows = [row(1, decision="no_diagnosis", category=None, score="0.3044")]
    item = client.get("/api/v1/incidents", headers=AUTH).json()["items"][0]
    assert item["abstained"] is True
    assert item["top_category"] is None
    assert item["top_score"] == pytest.approx(0.3044)


def test_an_incident_with_no_correlation_yet_has_no_score_and_is_not_abstained(client, fake):
    fake.rows = [row(1, decision=None, category=None, score=None, ticks=0)]
    item = client.get("/api/v1/incidents", headers=AUTH).json()["items"][0]
    assert item["top_score"] is None
    assert item["abstained"] is False
    assert item["pipeline_stage"] == "DETECTED"


def test_the_failure_family_comes_from_the_fingerprint(client, fake):
    fake.rows = [row(1, family="latency_degradation", workload="checkout")]
    assert client.get("/api/v1/incidents", headers=AUTH).json()["items"][0]["failure_family"] == "latency_degradation"


@pytest.mark.parametrize(
    "kwargs,stage",
    [
        ({"ticks": 2}, "CORRELATING"),
        ({"ticks": 4}, "DIAGNOSING"),
        ({"plan": {"action": "restart_pod"}}, "AWAITING APPROVAL"),
        ({"status": "verified"}, "VERIFIED"),
    ],
)
def test_the_pipeline_stage_is_derived_by_the_consoles_own_rule(client, fake, kwargs, stage):
    fake.rows = [row(1, **kwargs)]
    assert client.get("/api/v1/incidents", headers=AUTH).json()["items"][0]["pipeline_stage"] == stage


def test_repeated_signals_for_one_fault_collapse_by_default(client, fake):
    fake.rows = [
        row(1, minutes_ago=4, score="0.40", category="memory_exhaustion"),
        row(2, minutes_ago=6, score="0.69", category="memory_exhaustion"),
    ]
    body = client.get("/api/v1/incidents", headers=AUTH).json()
    assert len(body["items"]) == 1
    item = body["items"][0]
    assert item["signal_count"] == 2
    assert item["top_score"] == pytest.approx(0.69)  # the strongest signal represents the group
    assert item["first_seen"].startswith("2026-10-15T19:54")


def test_deduplication_can_be_turned_off(client, fake):
    fake.rows = [row(1, minutes_ago=4), row(2, minutes_ago=6)]
    assert len(client.get("/api/v1/incidents?dedupe=false", headers=AUTH).json()["items"]) == 2


def test_the_same_fault_hours_later_is_a_new_incident(client, fake):
    fake.rows = [row(1, minutes_ago=4), row(2, minutes_ago=240)]
    assert len(client.get("/api/v1/incidents", headers=AUTH).json()["items"]) == 2


@pytest.mark.parametrize("limit", [0, -1, 201])
def test_the_limit_is_bounded(client, limit):
    assert client.get(f"/api/v1/incidents?limit={limit}", headers=AUTH).status_code == 422


def test_the_limit_caps_the_items_returned(client, fake):
    fake.rows = [row(i, minutes_ago=i, workload=f"svc{i}") for i in range(1, 8)]
    assert len(client.get("/api/v1/incidents?limit=3", headers=AUTH).json()["items"]) == 3


def test_an_empty_system_is_an_empty_list_not_an_error(client, fake):
    body = client.get("/api/v1/incidents", headers=AUTH).json()
    assert body["items"] == []
    assert body["counts"] == {"active": 0, "past": 0}


# --- one incident ----------------------------------------------------------


def detail(client, fake, incident=REAL_INCIDENT):
    fake.incidents[str(incident["incident_id"])] = incident
    return client.get(f"/api/v1/incidents/{incident['incident_id']}", headers=AUTH)


def test_a_real_incident_maps_to_a_full_detail(client, fake):
    response = detail(client, fake)
    assert response.status_code == 200
    body = response.json()

    assert body["summary"]["incident_id"] == "f40186c7-b18a-44cc-a23d-e1df155be8a3"
    assert body["summary"]["workload"] == "payment"
    assert body["summary"]["top_category"] == "memory_exhaustion"
    assert body["summary"]["pipeline_stage"] == "AWAITING APPROVAL"

    assert body["scope"]["pod"] == "payment-569747db9f-4ljvz"
    assert body["scope"]["namespace"] == "demo"
    assert body["scope"]["upstream_services"] == ["checkout"]
    assert body["scope"]["downstream_services"] == []

    correlation = body["correlation"]
    assert correlation["decision"] == "candidate"
    assert correlation["abstain_threshold"] == 0.35
    assert correlation["correlation_version"] == "1.2"
    top = correlation["hypotheses"][0]
    assert top["category"] == "memory_exhaustion"
    assert top["hypothesis_score"] == pytest.approx(0.6941)
    assert top["signals"][0] == {"name": "oom_killed", "activation": 1.0, "contribution": 0.45}
    assert "k8s_resource_event:2508" in top["supporting_evidence_refs"]


def test_evidence_is_a_stable_sorted_list_with_its_sources(client, fake):
    evidence = detail(client, fake).json()["evidence"]
    assert [e["feature"] for e in evidence] == sorted(e["feature"] for e in evidence)
    by_name = {e["feature"]: e for e in evidence}
    assert by_name["oom_killed_count"]["value"] == 1
    assert by_name["oom_killed_count"]["evidence_refs"] == ["k8s_resource_event:2508"]
    assert by_name["restart_delta"]["detail"] == {"max": 16, "min": 15}
    assert by_name["error_rate_delta"]["value"] is None
    assert by_name["error_rate_delta"]["evidence_refs"] == []


def test_the_plain_language_narrative_comes_from_the_consoles_own_code(client, fake):
    narrative = detail(client, fake).json()["narrative"]
    assert narrative["headline"]
    assert isinstance(narrative["findings"], list) and narrative["findings"]
    assert narrative["verdict"]["decided"] is True
    assert narrative["verdict"]["category"] == "memory_exhaustion"
    assert isinstance(narrative["contradictions"], list)


def test_the_frozen_snapshot_and_its_hash_are_exposed(client, fake):
    snapshot = detail(client, fake).json()["snapshot"]
    assert snapshot == {
        "evidence_snapshot_id": "EVT-f40186c7-b18a-44cc-a23d-e1df155be8a3-v1",
        "snapshot_hash": "acf32fe8bd6750500ece3088895d101eaf7df3f5128090cf3f908b8cba729ece",
    }


def test_no_snapshot_is_null(client, fake):
    incident = {**REAL_INCIDENT, "evidence_snapshot_id": None, "snapshot_hash": None}
    assert detail(client, fake, incident).json()["snapshot"] is None


# --- remediation: read-only state of the five stages ---------------------------


def _stages(body):
    return {name: (stage["status"], stage["lines"]) for name, stage in body["remediation"].items()}


def test_a_diagnosed_incident_has_a_plan_and_an_allowed_policy_but_nothing_acted_on(client, fake):
    stages = _stages(detail(client, fake).json())
    assert stages["plan"] == ("complete", ["restart_pod -> payment", "risk LOW"])
    assert stages["policy"] == ("complete", ["allowed - awaiting human approval", "risk LOW"])
    # Approval, execution and verification only report what was recorded: nothing yet.
    assert stages["approval"] == ("pending", ["awaiting a human decision"])
    assert stages["execution"] == ("pending", ["nothing approved yet"])
    assert stages["verification"] == ("pending", ["nothing executed yet"])


def test_an_approved_executed_and_verified_remediation_is_reported_as_recorded(client, fake):
    incident = {
        **REAL_INCIDENT,
        "remediation_outcome": {
            "approval": {"decision": "approved", "actor_id": "operator"},
            "execution": {"applied": True, "action": "restart_pod", "target": "payment-569747db9f-4ljvz"},
            "verification": {"remediation_verified": True},
        },
    }
    stages = _stages(detail(client, fake, incident).json())
    assert stages["approval"] == ("complete", ["approved by operator"])
    assert stages["execution"] == ("complete", ["restart_pod applied to payment-569747db9f-4ljvz"])
    assert stages["verification"][0] == "complete"


def test_a_rejected_plan_is_reported_as_rejected_and_nothing_ran(client, fake):
    incident = {**REAL_INCIDENT, "remediation_outcome": {"approval": {"decision": "rejected", "actor_id": "sam"}}}
    stages = _stages(detail(client, fake, incident).json())
    assert stages["approval"] == ("rejected", ["rejected by sam"])
    assert stages["execution"][0] == "pending"


def test_an_execution_that_failed_is_reported_as_failed_with_its_error(client, fake):
    incident = {
        **REAL_INCIDENT,
        "remediation_outcome": {
            "approval": {"decision": "approved", "actor_id": "operator"},
            "execution": {"applied": False, "error": "forbidden: pods/delete"},
        },
    }
    stages = _stages(detail(client, fake, incident).json())
    assert stages["execution"] == ("failed", ["forbidden: pods/delete"])


def test_the_policy_engines_rate_limit_shows_as_a_denial(client, fake):
    # The number of recorded attempts comes from the database and feeds the policy check.
    fake.attempts[str(REAL_INCIDENT["incident_id"])] = policy_engine.RATE_LIMIT
    status, lines = _stages(detail(client, fake).json())["policy"]
    assert status == "denied"
    assert "rate limit reached" in lines[0]
    assert ("count_remediation_attempts", str(REAL_INCIDENT["incident_id"])) in fake.calls


def test_an_incident_with_no_diagnosis_yet_has_nothing_to_plan(client, fake):
    incident = {**REAL_INCIDENT, "correlation_result": None}
    stages = _stages(detail(client, fake, incident).json())
    assert stages["plan"] == ("pending", ["waiting for a diagnosis"])
    assert stages["policy"][0] == "pending"


def test_the_api_and_the_consoles_graph_report_the_same_remediation_stages(client, fake):
    # One function decides this; the API must not re-derive it.
    incident = {**REAL_INCIDENT, "remediation_outcome": {"approval": {"decision": "rejected", "actor_id": "sam"}}}
    body = detail(client, fake, incident).json()["remediation"]
    graph = {node["id"]: node for node in pipeline.build_graph(incident)["nodes"]}
    for api_name, node_id in (
        ("plan", "remediation_plan"),
        ("policy", "policy_check"),
        ("approval", "approval"),
        ("execution", "execute"),
        ("verification", "verify"),
    ):
        assert body[api_name] == {"status": graph[node_id]["status"], "lines": graph[node_id]["lines"]}


def test_the_evidence_window_and_pointers_are_exposed(client, fake):
    pointers = detail(client, fake).json()["evidence_pointers"]
    assert pointers["window"]["start"].startswith("2026-10-15T19:31:59")
    assert pointers["pods"] == ["checkout-5ddddb6955-522f5", "payment-569747db9f-4ljvz"]
    assert len(pointers["trace_ids"]) == 2


def test_the_llm_diagnosis_is_null_because_the_live_pipeline_has_none(client, fake):
    assert detail(client, fake).json()["diagnosis"] is None


# --- shadow reasoning: the LLM's separate, labelled opinion (ADR-007) ------------

SHADOW_ROW = {
    "event_id": 41,
    "occurred_at": ago(1),
    "payload": {
        "mode": "shadow",
        "configuration": "full",
        "generated_at": "2026-10-15T19:59:00+00:00",
        "duration_seconds": 31.4,
        "based_on": {"enrichment_ticks": 4, "correlation_version": "1.2"},
        "result": {
            "decision": "confirm_candidate",
            "selected_hypothesis": "memory_exhaustion",
            "alternative_hypothesis": "cpu_throttling",
            "supporting_evidence": ["k8s_resource_event:2508"],
            "contradictory_evidence": [],
            "reasoning_confidence": 0.85,
            "needs_more_data": False,
            "rationale": "Repeated OOM kills on the payment container.",
            "grounding": {"grounded": True, "hallucinated_refs": [], "problems": []},
            "evidence_calls": 1,
            "provider": {"name": "ollama", "model": "qwen2.5:7b-instruct"},
            "prompt_version": "1.0",
            "retrieval": {
                "enabled": True,
                "categories": ["memory_exhaustion"],
                "chunk_ids": ["memory_exhaustion#0", "memory_exhaustion#1"],
                "knowledge_versions": ["1.0"],
            },
        },
    },
}


def with_shadow(fake, shadow, incident=REAL_INCIDENT):
    fake.shadows[str(incident["incident_id"])] = shadow


def test_an_incident_with_no_shadow_result_has_shadow_null(client, fake):
    body = detail(client, fake).json()
    assert body["shadow"] is None
    assert ("latest_shadow", str(REAL_INCIDENT["incident_id"])) in fake.calls


def test_a_shadow_result_is_exposed_and_labelled_as_shadow(client, fake):
    with_shadow(fake, SHADOW_ROW)
    shadow = detail(client, fake).json()["shadow"]
    assert shadow["mode"] == "shadow" and shadow["configuration"] == "full"
    assert shadow["generated_at"].startswith("2026-10-15T19:59:00")
    assert shadow["duration_seconds"] == 31.4
    assert (shadow["provider"], shadow["model"], shadow["prompt_version"]) == (
        "ollama",
        "qwen2.5:7b-instruct",
        "1.0",
    )
    assert shadow["decision"] == "confirm_candidate"
    assert shadow["selected_hypothesis"] == "memory_exhaustion"
    assert shadow["alternative_hypothesis"] == "cpu_throttling"
    assert shadow["reasoning_confidence"] == 0.85 and shadow["needs_more_data"] is False
    assert shadow["supporting_evidence"] == ["k8s_resource_event:2508"]
    assert shadow["grounded"] is True and shadow["grounding_problems"] == []
    assert shadow["evidence_calls"] == 1
    assert shadow["retrieval"] == {
        "enabled": True,
        "error": False,
        "categories": ["memory_exhaustion"],
        "chunk_ids": ["memory_exhaustion#0", "memory_exhaustion#1"],
        "knowledge_versions": ["1.0"],
    }


def test_a_shadow_result_never_changes_the_diagnosis_the_stage_or_the_plan(client, fake):
    without = detail(client, fake).json()
    with_shadow(fake, SHADOW_ROW)
    with_it = detail(client, fake).json()
    assert with_it["diagnosis"] is None  # the LLM's opinion is not the diagnosis
    for key in ("summary", "correlation", "remediation", "narrative", "evidence", "snapshot"):
        assert with_it[key] == without[key], key


def test_an_ungrounded_shadow_result_says_so(client, fake):
    row = {
        **SHADOW_ROW,
        "payload": {
            **SHADOW_ROW["payload"],
            "result": {
                **SHADOW_ROW["payload"]["result"],
                "grounding": {
                    "grounded": False,
                    "problems": ["cited evidence reference ids that do not exist: k8s_resource_event:999"],
                },
            },
        },
    }
    with_shadow(fake, row)
    shadow = detail(client, fake).json()["shadow"]
    assert shadow["grounded"] is False
    assert "k8s_resource_event:999" in shadow["grounding_problems"][0]


def test_a_malformed_shadow_result_degrades_to_nulls_not_a_500(client, fake):
    # A model can leave fields out or send the wrong type; the incident page must still load.
    with_shadow(
        fake,
        {
            "event_id": 7,
            "occurred_at": ago(2),
            "payload": {
                "generated_at": "not a time",
                "unexpected": {"a": 1},
                "result": {
                    "needs_more_data": "yes",
                    "supporting_evidence": "k8s_resource_event:1",
                    "evidence_calls": True,
                    "reasoning_confidence": "high",
                    "retrieval": "disabled",
                },
            },
        },
    )
    response = detail(client, fake)
    assert response.status_code == 200
    shadow = response.json()["shadow"]
    assert shadow["mode"] == "shadow"
    assert shadow["generated_at"].startswith("2026-10-15T19:58:00")  # falls back to the event's own time
    assert shadow["needs_more_data"] is None and shadow["evidence_calls"] is None
    assert shadow["reasoning_confidence"] is None
    assert shadow["supporting_evidence"] == [] and shadow["retrieval"] is None
    assert shadow["selected_hypothesis"] is None


def test_a_failed_retrieval_is_reported_as_an_error(client, fake):
    row = {
        **SHADOW_ROW,
        "payload": {
            **SHADOW_ROW["payload"],
            "result": {**SHADOW_ROW["payload"]["result"], "retrieval": {"enabled": True, "error": True}},
        },
    }
    with_shadow(fake, row)
    retrieval = detail(client, fake).json()["shadow"]["retrieval"]
    assert retrieval["error"] is True and retrieval["chunk_ids"] == []


def test_an_abstained_incident_says_it_did_not_name_a_cause(client, fake):
    incident = {
        **REAL_INCIDENT,
        "remediation_plan": None,
        "correlation_result": {
            "decision": "no_diagnosis",
            "top_score": 0.3044,
            "top_category": None,
            "abstain_threshold": 0.35,
            "correlation_version": "1.2",
            "hypotheses": [REAL_INCIDENT["correlation_result"]["hypotheses"][1]],
        },
    }
    body = detail(client, fake, incident).json()
    assert body["narrative"]["verdict"]["decided"] is False
    assert body["narrative"]["verdict"]["category"] is None
    assert body["summary"]["abstained"] is True
    assert body["summary"]["top_category"] is None


def test_an_incident_with_nothing_built_yet_still_renders(client, fake):
    bare = {
        "incident_id": uuid.UUID(int=9),
        "fingerprint": "demo:payment-x:memory_exhaustion:1",
        "status": "open",
        "detected_at": ago(1),
        "enrichment_ticks": 0,
        "scope": None,
        "evidence_summary": None,
        "correlation_result": None,
        "evidence_pointers": None,
        "evidence_snapshot_id": None,
        "snapshot_hash": None,
        "diagnosis": None,
        "remediation_plan": None,
        "remediation_outcome": None,
    }
    body = detail(client, fake, bare).json()
    assert body["scope"] is None
    assert body["correlation"] is None
    assert body["evidence"] == []
    assert body["snapshot"] is None
    assert body["summary"]["pipeline_stage"] == "DETECTED"


def test_an_old_open_incident_is_aged_out_in_detail_too(client, fake):
    old = {**REAL_INCIDENT, "detected_at": ago(120)}
    summary = detail(client, fake, old).json()["summary"]
    assert summary["state"] == "past" and summary["aged_out"] is True


def test_an_unknown_incident_is_404(client):
    response = client.get(f"/api/v1/incidents/{uuid.UUID(int=404)}", headers=AUTH)
    assert response.status_code == 404
    assert response.json()["detail"] == "incident not found"


def test_a_malformed_incident_id_is_rejected_before_any_lookup(client, fake):
    assert client.get("/api/v1/incidents/not-a-uuid", headers=AUTH).status_code == 422
    assert fake.calls == []


# --- events ------------------------------------------------------------------


def events_for(fake, incident_id, count=5):
    fake.incidents[str(incident_id)] = REAL_INCIDENT
    fake.events[str(incident_id)] = [
        {
            "event_id": 100 + n,
            "event_type": "detected" if n == 0 else "context_built",
            "occurred_at": ago(10 - n),
            "actor_type": "system",
            "actor_id": None,
            "payload": {"tick": n} if n else None,
        }
        for n in range(count)
    ]


def test_events_come_oldest_first_with_a_cursor_for_the_next_page(client, fake):
    incident_id = REAL_INCIDENT["incident_id"]
    events_for(fake, incident_id)
    body = client.get(f"/api/v1/incidents/{incident_id}/events", headers=AUTH).json()
    assert [e["event_id"] for e in body["items"]] == [100, 101, 102, 103, 104]
    assert body["items"][0]["event_type"] == "detected"
    assert body["items"][1]["payload"] == {"tick": 1}
    assert body["next_after"] == 104
    assert body["incident_id"] == str(incident_id)


def test_the_after_cursor_returns_only_newer_events(client, fake):
    incident_id = REAL_INCIDENT["incident_id"]
    events_for(fake, incident_id)
    items = client.get(f"/api/v1/incidents/{incident_id}/events?after=102", headers=AUTH).json()["items"]
    assert [e["event_id"] for e in items] == [103, 104]


def test_an_exhausted_cursor_keeps_its_position(client, fake):
    incident_id = REAL_INCIDENT["incident_id"]
    events_for(fake, incident_id)
    body = client.get(f"/api/v1/incidents/{incident_id}/events?after=104", headers=AUTH).json()
    assert body["items"] == []
    assert body["next_after"] == 104


def test_the_events_limit_is_bounded(client, fake):
    incident_id = REAL_INCIDENT["incident_id"]
    events_for(fake, incident_id)
    for bad in (0, 501):
        assert client.get(f"/api/v1/incidents/{incident_id}/events?limit={bad}", headers=AUTH).status_code == 422
    assert len(client.get(f"/api/v1/incidents/{incident_id}/events?limit=2", headers=AUTH).json()["items"]) == 2


def test_events_for_an_unknown_incident_are_404(client):
    assert client.get(f"/api/v1/incidents/{uuid.UUID(int=404)}/events", headers=AUTH).status_code == 404


def test_a_negative_cursor_is_rejected(client, fake):
    incident_id = REAL_INCIDENT["incident_id"]
    events_for(fake, incident_id)
    assert client.get(f"/api/v1/incidents/{incident_id}/events?after=-1", headers=AUTH).status_code == 422


# --- status --------------------------------------------------------------------


class _Connection:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql):
        return None


def test_status_reports_the_service_and_a_working_database(client, monkeypatch):
    monkeypatch.setattr(v1.db, "get_connection", lambda: _Connection())
    body = client.get("/api/v1/status", headers=AUTH).json()
    assert body["service"] == "incidentgpt-core"
    assert body["api_version"] == "v1"
    assert body["database"] == "ok"
    assert body["time"].startswith("2026-10-15T20:00:00")


def test_status_says_so_when_the_database_is_down(client, monkeypatch):
    def broken():
        raise OSError("connection refused")

    monkeypatch.setattr(v1.db, "get_connection", broken)
    response = client.get("/api/v1/status", headers=AUTH)
    assert response.status_code == 200
    assert response.json()["database"] == "unavailable"


def test_a_database_outage_is_a_503_not_a_traceback(monkeypatch):
    import psycopg

    def broken():
        raise psycopg.OperationalError("could not connect")

    monkeypatch.setattr(v1.db, "get_connection", broken)
    with pytest.raises(v1.HTTPException) as caught:
        next(v1.db_conn())
    assert caught.value.status_code == 503


# --- the API is closed by default ------------------------------------------------


def api_get_routes():
    return [r for r in v1.router.routes if r.path.startswith("/api/v1") and "GET" in r.methods]


def dummy_path(path: str) -> str:
    return path.replace("{incident_id}", str(uuid.UUID(int=1)))


def test_there_are_routes_to_check():
    assert len(api_get_routes()) >= 4


def test_every_route_refuses_a_caller_without_a_token(client, fake):
    for route in api_get_routes():
        assert client.get(dummy_path(route.path)).status_code == 401, route.path


def test_every_route_refuses_a_wrong_token(client, fake):
    for route in api_get_routes():
        response = client.get(dummy_path(route.path), headers={"Authorization": "Bearer " + "x" * 40})
        assert response.status_code == 401, route.path


def test_an_unauthenticated_call_never_reaches_the_data(client, fake):
    for route in api_get_routes():
        client.get(dummy_path(route.path))
    assert fake.calls == []


def test_every_route_is_unavailable_when_the_api_is_not_configured(client, monkeypatch):
    monkeypatch.delenv("INCIDENTGPT_API_TOKENS")
    for route in api_get_routes():
        assert client.get(dummy_path(route.path), headers=AUTH).status_code == 503, route.path


def test_responses_are_never_cached(client, fake):
    fake.rows = [row(1)]
    assert client.get("/api/v1/incidents", headers=AUTH).headers["cache-control"] == "no-store"
    assert client.get("/api/v1/status", headers=AUTH).headers["cache-control"] == "no-store"


def test_a_read_token_cannot_change_anything_because_nothing_can_be_changed():
    # Phase 1 is read-only: no route accepts a write method.
    methods = {m for r in v1.router.routes for m in r.methods}
    assert methods <= {"GET", "HEAD"}


# --- the effective diagnosis (ADR-010) -------------------------------------------------------
# `top_category` and `abstained` stay the rules' own correlation facts; the diagnosis the incident actually
# has (the AI's, a labelled fallback, or the rules') is reported in new fields, so an older consumer keeps
# reading what it always read.


def _diagnosis_fields(summary):
    return (
        summary["diagnosis_state"],
        summary["diagnosis_category"],
        summary["diagnosis_source"],
        summary["diagnosis_label"],
    )


def test_summary_has_diagnosis_fields_in_rules_mode(client, fake):
    fake.rows = [row(1)]
    first = client.get("/api/v1/incidents?dedupe=false", headers=AUTH).json()["items"][0]
    assert _diagnosis_fields(first) == ("diagnosed", "memory_exhaustion", "rules", "rules")


def test_summary_ai_abstained_overrides_rules_category(client, fake):
    abstained = ai_record(status="abstained", category=None)
    fake.rows = [{**row(1), "rules_category": "memory_exhaustion", "ai_diagnosis": abstained}]
    first = client.get("/api/v1/incidents?dedupe=false", headers=AUTH).json()["items"][0]
    assert first["top_category"] == "memory_exhaustion"  # the rules' own fact, unchanged
    assert _diagnosis_fields(first) == ("abstained", None, "ai", "AI abstained")


def test_summary_of_a_detail_record_carries_the_diagnosis_fields(client, fake):
    body = detail(client, fake, {**REAL_INCIDENT, "diagnosis": ai_record()}).json()
    assert _diagnosis_fields(body["summary"]) == ("diagnosed", "cpu_throttling", "ai", "AI diagnosis")
    assert body["summary"]["top_category"] == "memory_exhaustion"


def test_detail_effective_diagnosis_ai_diagnosed(client, fake):
    body = detail(client, fake, {**REAL_INCIDENT, "diagnosis": ai_record()}).json()
    eff = body["effective_diagnosis"]
    assert (eff["state"], eff["source"], eff["label"], eff["category"]) == (
        "diagnosed", "ai", "AI diagnosis", "cpu_throttling"
    )
    assert eff["model"] == "lovable-gateway:google/gemini-3.8-flash"
    assert eff["explanation"] == "Throttling is at 90 percent."
    assert eff["confidence"] == pytest.approx(0.85) and eff["grounded"] is True
    assert eff["generated_at"].startswith("2026-10-26T20:00:00")
    # The plan and the story follow the effective category, not the rules'.
    assert body["remediation"]["plan"]["lines"][0] == "scale_replicas -> payment"
    assert body["narrative"]["verdict"]["category"] == "cpu_throttling"
    # The raw stored record is still reported as it is.
    assert body["diagnosis"]["category"] == "cpu_throttling"


def test_detail_effective_diagnosis_pending(client, fake, monkeypatch):
    monkeypatch.setenv("INCIDENTGPT_DIAGNOSIS_MODE", "ai")
    body = detail(client, fake).json()
    eff = body["effective_diagnosis"]
    assert (eff["state"], eff["label"], eff["category"]) == ("pending", "the AI is reasoning", None)
    assert body["remediation"]["plan"]["lines"] == ["waiting for a diagnosis"]


def test_detail_fallback_reports_its_reason(client, fake):
    body = detail(client, fake, {**REAL_INCIDENT, "diagnosis": fallback("timeout")}).json()
    eff = body["effective_diagnosis"]
    assert (eff["source"], eff["label"], eff["category"], eff["fallback_reason"]) == (
        "rules", "rules (AI unavailable)", "memory_exhaustion", "timeout"
    )


def test_old_fields_unchanged_in_rules_mode(client, fake):
    body = detail(client, fake).json()
    assert body["summary"]["top_category"] == "memory_exhaustion"
    assert body["diagnosis"] is None
    assert (body["effective_diagnosis"]["source"], body["effective_diagnosis"]["label"]) == ("rules", "rules")
    assert body["seen_before"] is None


def test_openapi_includes_new_fields():
    schemas = openapi.build_schema()["components"]["schemas"]
    for name in ("diagnosis_state", "diagnosis_category", "diagnosis_source", "diagnosis_label"):
        assert name in schemas["IncidentSummary"]["properties"], name
    for name in ("effective_diagnosis", "seen_before"):
        assert name in schemas["IncidentDetail"]["properties"], name
    assert "EffectiveDiagnosisView" in schemas
    assert "SeenBefore" in schemas


# --- seen before (ADR-011) -------------------------------------------------------------------------
# The memory is looked up when the page is read: it appears as soon as the incident is scoped, before any
# model has answered, and in rules mode. The lookup is stubbed here (conftest installs an inert one); its own
# behaviour is tested against Postgres in test_memory_recall.py.


def _seen(unavailable=None):
    return recall.SeenBefore(
        occurrences=7,
        attempts=8,
        last_seen=NOW,
        actions=[recall.ActionStat("restart_pod", 7, 1)],
        average_seconds_to_resolve=190.0,
        recent_cases=[recall.CaseRef("c1", NOW, "verified", "restart_pod", "payment", "ground_truth", False)],
        unavailable=unavailable,
    )


def test_detail_includes_seen_before(client, fake, monkeypatch):
    monkeypatch.setattr(v1.memory_recall, "seen_before_for_incident", lambda conn, incident: _seen())
    seen = detail(client, fake).json()["seen_before"]
    assert (seen["occurrences"], seen["attempts"], seen["average_seconds_to_resolve"]) == (7, 8, 190.0)
    assert seen["actions"] == [{"action": "restart_pod", "verified": 7, "not_verified": 1}]
    assert seen["recent_cases"][0]["case_id"] == "c1"
    assert seen["recent_cases"][0]["confirmation"] == "ground_truth"
    assert seen["unavailable"] is None


def test_detail_reports_when_the_past_could_not_be_read(client, fake, monkeypatch):
    unreadable = recall.SeenBefore(0, 0, None, [], None, [], unavailable="OperationalError: connection lost")
    monkeypatch.setattr(v1.memory_recall, "seen_before_for_incident", lambda conn, incident: unreadable)
    seen = detail(client, fake).json()["seen_before"]
    assert seen["unavailable"] == "OperationalError: connection lost" and seen["occurrences"] == 0


def test_detail_seen_before_null_without_history(client, fake):
    assert detail(client, fake).json()["seen_before"] is None


def test_the_lookup_is_given_the_incident_being_read(client, fake, monkeypatch):
    asked = []
    monkeypatch.setattr(
        v1.memory_recall, "seen_before_for_incident", lambda conn, incident: asked.append(incident["incident_id"])
    )
    detail(client, fake)
    assert asked == [REAL_INCIDENT["incident_id"]]
