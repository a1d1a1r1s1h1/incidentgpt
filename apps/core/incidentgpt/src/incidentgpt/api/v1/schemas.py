"""Response schemas for the read-only JSON API (/api/v1).

These are the contract the frontend codes against, and the source of the
committed OpenAPI document (docs/api/openapi.json). Two rules shape them:

- The stable parts of an incident are typed (summary, scope, hypotheses,
  evidence features, snapshot). The parts that evolve with the pipeline
  (a feature's `detail`, the evidence pointers, an event payload) are
  deliberately open (`dict` / `Any`) so a new signal does not break
  every consumer.
- Nothing is invented. `state` is "active" or "past" and `aged_out` says
  a past incident merely got old: no stage of the pipeline has verified
  it was fixed, so the API never calls it "resolved". `diagnosis` (the
  LLM's) is null because the live pipeline does not run one.
"""
from __future__ import annotations

import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class ApiModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class OpenApiModel(BaseModel):
    """For documents the pipeline may add keys to."""

    model_config = ConfigDict(extra="allow")


class ServiceStatus(ApiModel):
    service: str
    api_version: str
    time: datetime.datetime
    database: Literal["ok", "unavailable"]


class IncidentSummary(ApiModel):
    incident_id: UUID
    status: str
    state: Literal["active", "past"]
    aged_out: bool
    detected_at: datetime.datetime
    first_seen: datetime.datetime
    signal_count: int
    fingerprint: str
    failure_family: str | None
    workload: str | None
    decision: str | None
    top_category: str | None
    top_score: float | None
    abstained: bool
    pipeline_version: str | None
    pipeline_stage: str
    enrichment_ticks: int


class IncidentCounts(ApiModel):
    active: int
    past: int


class IncidentList(ApiModel):
    items: list[IncidentSummary]
    counts: IncidentCounts
    as_of: datetime.datetime
    active_window_minutes: int


class Scope(OpenApiModel):
    pod: str | None = None
    node: str | None = None
    namespace: str | None = None
    deployment: str | None = None
    replicaset: str | None = None
    services: list[str] = []
    upstream_services: list[str] = []
    downstream_services: list[str] = []


class Signal(ApiModel):
    name: str
    activation: float
    contribution: float


class Hypothesis(ApiModel):
    category: str
    hypothesis_score: float
    signals: list[Signal]
    supporting_evidence_refs: list[str]


class Correlation(ApiModel):
    decision: str | None
    top_category: str | None
    top_score: float | None
    abstain_threshold: float | None
    correlation_version: str | None
    hypotheses: list[Hypothesis]


class EvidenceFeature(ApiModel):
    feature: str
    value: Any = None
    detail: dict[str, Any] | None = None
    evidence_refs: list[str]


class Verdict(ApiModel):
    decided: bool
    category: str | None
    score: float | None
    summary: str
    next_step: str


class Narrative(ApiModel):
    headline: str
    findings: list[str]
    verdict: Verdict
    contradictions: list[str]


class Snapshot(ApiModel):
    evidence_snapshot_id: str
    snapshot_hash: str | None


class IncidentDetail(ApiModel):
    summary: IncidentSummary
    scope: Scope | None
    correlation: Correlation | None
    evidence: list[EvidenceFeature]
    evidence_pointers: dict[str, Any] | None
    narrative: Narrative
    # The LLM's diagnosis. Null: the live pipeline is rules-only.
    diagnosis: dict[str, Any] | None
    snapshot: Snapshot | None


class IncidentEvent(ApiModel):
    event_id: int
    event_type: str
    occurred_at: datetime.datetime
    actor_type: str
    actor_id: str | None
    payload: Any = None


class IncidentEventList(ApiModel):
    incident_id: UUID
    items: list[IncidentEvent]
    # Pass as `after` to get only newer events; unchanged when none are new.
    next_after: int
