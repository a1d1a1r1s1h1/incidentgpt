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
  it was fixed, so the API never calls it "resolved". `top_category` and
  `abstained` are always the deterministic rules' own conclusion; the
  diagnosis the incident actually has (the AI's, a labelled fallback to the
  rules, or the rules') is `effective_diagnosis`, with its `source` and
  `label` (ADR-010). The raw stored AI record is `diagnosis` (null unless
  the AI made the diagnosis); an LLM run beside the pipeline in shadow mode
  is reported separately, labelled, as `shadow`.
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
    # The diagnosis the incident actually has (ADR-010), and who made it. `top_category` above is the
    # rules' own conclusion either way.
    diagnosis_state: Literal["pending", "diagnosed", "proposed", "abstained"]
    diagnosis_category: str | None
    diagnosis_source: Literal["rules", "ai"]
    diagnosis_label: str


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


class RemediationStage(ApiModel):
    """One remediation stage, as the console's pipeline graph shows it.

    pending: not reached yet. complete: done. abstained: the planner has no
    automated action for this category. denied: the policy engine refused the
    plan. rejected: a person declined it. failed: it ran and did not work (or did
    not verify).
    """

    status: Literal["pending", "complete", "abstained", "denied", "rejected", "failed"]
    lines: list[str]


class Remediation(ApiModel):
    """What the console decided and recorded about acting on this incident.

    Read-only: nothing here can approve, reject or run anything. The plan and the
    policy check are recomputed from the incident on every request; approval,
    execution and verification only report what was recorded when a person and the
    cluster acted (they stay `pending` until then).
    """

    plan: RemediationStage
    policy: RemediationStage
    approval: RemediationStage
    execution: RemediationStage
    verification: RemediationStage


class ShadowRetrieval(ApiModel):
    enabled: bool
    error: bool
    categories: list[str]
    chunk_ids: list[str]
    knowledge_versions: list[str]


class ShadowReasoning(ApiModel):
    """What the LLM said about this incident, run beside the pipeline (ADR-007). NOT the diagnosis.

    The pipeline's diagnosis is the rules' (`correlation`); `diagnosis` stays null. This is the
    newest `reasoning_shadow` event, recorded by an optional worker that is off by default and
    never writes the diagnosis, the status or the remediation plan. Null: no shadow result for this
    incident (the worker is off, or it has not reached the incident yet).
    """

    mode: Literal["shadow"]
    configuration: str | None
    generated_at: datetime.datetime | None
    duration_seconds: float | None
    provider: str | None
    model: str | None
    prompt_version: str | None
    decision: str | None
    selected_hypothesis: str | None
    alternative_hypothesis: str | None
    reasoning_confidence: float | None
    needs_more_data: bool | None
    rationale: str | None
    supporting_evidence: list[str]
    contradictory_evidence: list[str]
    # Whether its citations exist in this incident's real evidence (reported, not hidden).
    grounded: bool | None
    grounding_problems: list[str]
    evidence_calls: int | None
    retrieval: ShadowRetrieval | None


class EffectiveDiagnosisView(ApiModel):
    """What the diagnosis of this incident is, and who made it (ADR-010).

    `pending`: no conclusion yet (gathering evidence, or the AI is reasoning). `diagnosed`: `category` is a
    cause the planner can act on. `proposed`: the AI named a cause outside the taxonomy (`proposed_cause`),
    shown and never planned from. `abstained`: nobody named a cause. `source` is `ai` when the AI decided
    and `rules` otherwise; a `rules` result after the AI failed carries a `fallback_reason` and says so in
    `label`.
    """

    state: Literal["pending", "diagnosed", "proposed", "abstained"]
    source: Literal["rules", "ai"]
    label: str
    category: str | None
    proposed_cause: str | None
    explanation: str | None
    confidence: float | None
    model: str | None
    grounded: bool | None
    fallback_reason: Literal["ai_failed", "ungrounded", "timeout", "not_run"] | None
    similar_cases: list[str]
    cases_unavailable: str | None
    generated_at: datetime.datetime | None


class ActionStat(ApiModel):
    """How an action fared on this pattern: attempts that were verified, and those that were not."""

    action: str
    verified: int
    not_verified: int


class CaseRef(ApiModel):
    case_id: str
    concluded_at: datetime.datetime
    outcome: str
    action: str | None
    workload: str
    # unconfirmed | ground_truth | human: how sure anyone is that the diagnosis recorded was right. A
    # verified fix does not confirm a diagnosis (a restart clears many unrelated conditions).
    confirmation: str
    disputed: bool


class SeenBefore(ApiModel):
    """What the incident memory recalls for an incident like this one (ADR-011).

    Looked up when the page is read, so it appears as soon as the incident is scoped, before any model has
    answered, and in rules mode. `occurrences` counts incidents; `attempts` counts approvals and rejections
    that concluded. `unavailable` is set when the past could not be read: that is shown, never an empty
    history. An active incident reads the rollup; a concluded one counts only what came before it.
    """

    occurrences: int
    attempts: int
    last_seen: datetime.datetime | None
    actions: list[ActionStat]
    average_seconds_to_resolve: float | None
    recent_cases: list[CaseRef]
    unavailable: str | None


class IncidentDetail(ApiModel):
    summary: IncidentSummary
    scope: Scope | None
    correlation: Correlation | None
    evidence: list[EvidenceFeature]
    evidence_pointers: dict[str, Any] | None
    narrative: Narrative
    # The raw stored AI record (ADR-010). Null unless the AI made the diagnosis; `effective_diagnosis`
    # is the interpreted result, and `shadow` the LLM's separate opinion when it ran beside the rules.
    diagnosis: dict[str, Any] | None
    effective_diagnosis: EffectiveDiagnosisView
    remediation: Remediation
    shadow: ShadowReasoning | None
    snapshot: Snapshot | None
    # Past incidents like this one (ADR-011). Null when there is nothing to say.
    seen_before: SeenBefore | None = None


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


# --- infrastructure and resource metrics ----------------------------------
# Read from Prometheus (node-exporter and kube-state-metrics). Every optional part is
# nullable on purpose: null means "could not be read" (and the part is named in
# `unavailable`), never zero or a default. A missing answer must not read as a value.


class NodeHealth(ApiModel):
    name: str
    ready: bool
    #: Node conditions that are currently true: MemoryPressure, DiskPressure, PIDPressure.
    pressure: list[str]


class PodCounts(ApiModel):
    #: Running and not restarting (so the four counts partition the pods).
    running: int
    pending: int
    #: Failed or Unknown.
    failed: int
    #: Pods whose containers restarted in the last 10 minutes.
    restarting: int


class NodeCounts(ApiModel):
    ready: int
    not_ready: int


class DeploymentCounts(ApiModel):
    #: At or above their desired replicas.
    available: int
    degraded: int


class KubeHealth(ApiModel):
    """Cluster-wide counts, from kube-state-metrics."""

    pods: PodCounts
    nodes: NodeCounts
    deployments: DeploymentCounts


class TopologyNode(ApiModel):
    #: "node:<name>" or "workload:<deployment>".
    id: str
    kind: Literal["node", "workload"]
    name: str
    status: Literal["healthy", "degraded", "critical", "unknown"]


class TopologyEdge(ApiModel):
    source: str
    target: str


class Topology(ApiModel):
    """Nodes, and the application namespace's workloads, joined where pods really run."""

    nodes: list[TopologyNode]
    edges: list[TopologyEdge]


class InfrastructureHealth(ApiModel):
    as_of: datetime.datetime
    #: The namespace the workloads in `topology` belong to.
    namespace: str
    #: From configuration (CLUSTER_NAME); Kubernetes does not report its own name.
    cluster_name: str | None
    nodes: list[NodeHealth] | None
    kube: KubeHealth | None
    topology: Topology | None
    #: Which of nodes / kube / topology could not be read.
    unavailable: list[str]


class ValuePoint(ApiModel):
    t: datetime.datetime
    #: Percent 0-100 by node name. A node with no sample at `t` is absent, not zero.
    values: dict[str, float]


class NodeSeries(ApiModel):
    nodes: list[str]
    points: list[ValuePoint]


class NetworkPoint(ApiModel):
    t: datetime.datetime
    rx_mb_s: float
    tx_mb_s: float
    errors_per_s: float


class MetricPoint(ApiModel):
    t: datetime.datetime
    value: float


class MetricSeries(ApiModel):
    """One measurement of one incident, as Prometheus recorded it. Where several pods answer, the series is the
    highest of them at each time, and `label` says so."""

    name: str
    label: str
    #: "%" is percent (of the limit, or of periods); the others count things.
    unit: Literal["%", "replicas", "restarts"]
    points: list[MetricPoint]


class IncidentMetrics(ApiModel):
    """The incident's own numbers over its evidence window (and a little before and after it).

    Nothing is invented: a series that could not be read is absent and named in `unavailable`; it is never a
    zero or a default."""

    as_of: datetime.datetime
    window_start: datetime.datetime
    window_end: datetime.datetime
    step_seconds: int
    series: list[MetricSeries]
    unavailable: list[str]


class ResourceMetrics(ApiModel):
    as_of: datetime.datetime
    minutes: int
    step_seconds: int
    cpu: NodeSeries | None
    memory: NodeSeries | None
    network: list[NetworkPoint] | None
    #: Which of cpu / memory / network could not be read.
    unavailable: list[str]
