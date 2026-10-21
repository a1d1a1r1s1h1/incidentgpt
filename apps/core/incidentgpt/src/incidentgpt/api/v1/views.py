"""Database rows -> /api/v1 response models.

Everything the console decides -- what is active, what is a duplicate
signal, which pipeline stage an incident has reached, the plain-language
verdict -- is decided by the console's own functions in triage.py and
narrative.py, called from here. This module only reshapes their output;
it does not re-derive any of it, so the API and the HTML console cannot
disagree about an incident.
"""
from __future__ import annotations

import datetime
from typing import Any

from incidentgpt import narrative, pipeline, triage
from incidentgpt.api.v1 import schemas


def _number(value: Any) -> float | None:
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


def _failure_family(fingerprint: str | None) -> str | None:
    # fingerprint = namespace:workload:failure_family:time_bucket
    return triage._family(fingerprint) or None  # the console's own parsing


def _stage_for_list_row(row: dict[str, Any]) -> str:
    """The console's stage rule, applied to the columns a list row carries.

    A list row has the decision and the plan but not the full correlation
    or evidence documents; any decision means a correlation exists, which
    is all pipeline_stage needs from them.
    """
    return triage.pipeline_stage(
        {
            "status": row.get("status"),
            "remediation_plan": row.get("remediation_plan"),
            "diagnosis": None,
            "correlation_result": {"decision": row["decision"]} if row.get("decision") else None,
            "evidence_summary": None,
            "enrichment_ticks": row.get("enrichment_ticks") or 0,
        }
    )


def summary_from_row(row: dict[str, Any], *, state: str, aged_out: bool) -> schemas.IncidentSummary:
    """One entry of detector.repository.list_incidents (optionally
    collapsed by triage.deduplicate_incidents)."""
    decision = row.get("decision")
    return schemas.IncidentSummary(
        incident_id=row["incident_id"],
        status=row["status"],
        state=state,  # type: ignore[arg-type]
        aged_out=aged_out,
        detected_at=row["detected_at"],
        first_seen=row.get("first_seen") or row["detected_at"],
        signal_count=row.get("signal_count") or 1,
        fingerprint=row["fingerprint"],
        failure_family=_failure_family(row["fingerprint"]),
        workload=row.get("workload"),
        decision=decision,
        top_category=row.get("diagnosis"),
        top_score=_number(row.get("top_score")),
        abstained=decision == "no_diagnosis",
        pipeline_version=row.get("pipeline_version"),
        pipeline_stage=_stage_for_list_row(row),
        enrichment_ticks=row.get("enrichment_ticks") or 0,
    )


def _summary_from_record(incident: dict[str, Any], now: datetime.datetime) -> schemas.IncidentSummary:
    correlation = incident.get("correlation_result") or {}
    scope = incident.get("scope") or {}
    active, past = triage.partition_incidents(
        [{"status": incident.get("status"), "detected_at": incident["detected_at"]}], now=now
    )
    decision = correlation.get("decision")
    return schemas.IncidentSummary(
        incident_id=incident["incident_id"],
        status=incident["status"],
        state="active" if active else "past",
        aged_out=bool(past and past[0]["aged_out"]),
        detected_at=incident["detected_at"],
        first_seen=incident["detected_at"],
        signal_count=1,
        fingerprint=incident["fingerprint"],
        failure_family=_failure_family(incident["fingerprint"]),
        workload=scope.get("deployment"),
        decision=decision,
        top_category=correlation.get("top_category"),
        top_score=_number(correlation.get("top_score")),
        abstained=decision == "no_diagnosis",
        pipeline_version=correlation.get("correlation_version"),
        pipeline_stage=triage.pipeline_stage(incident),
        enrichment_ticks=incident.get("enrichment_ticks") or 0,
    )


def _evidence(summary: dict[str, Any] | None) -> list[schemas.EvidenceFeature]:
    features = []
    for name, entry in sorted((summary or {}).items()):
        entry = entry if isinstance(entry, dict) else {"value": entry}
        features.append(
            schemas.EvidenceFeature(
                feature=name,
                value=entry.get("value"),
                detail=entry.get("detail"),
                evidence_refs=list(entry.get("evidence_refs") or []),
            )
        )
    return features


def _remediation(incident: dict[str, Any], recent_attempts: int) -> schemas.Remediation:
    """The five remediation stages, exactly as the console's own graph computes them."""
    stages = pipeline.remediation_stages(incident, recent_attempts=recent_attempts)

    def stage(node_id: str) -> schemas.RemediationStage:
        return schemas.RemediationStage(**stages[node_id])

    return schemas.Remediation(
        plan=stage("remediation_plan"),
        policy=stage("policy_check"),
        approval=stage("approval"),
        execution=stage("execute"),
        verification=stage("verify"),
    )


def detail_from_record(
    incident: dict[str, Any], *, now: datetime.datetime, recent_attempts: int = 0
) -> schemas.IncidentDetail:
    """The full record detector.repository.get_incident returns.

    `recent_attempts` is how many remediation attempts were already recorded for
    this incident (the policy engine's rate limit reads it); the caller holds the
    database connection, so it supplies it.
    """
    scope = incident.get("scope")
    correlation = incident.get("correlation_result")
    story = narrative.summarise(scope, incident.get("evidence_summary"), correlation)
    snapshot_id = incident.get("evidence_snapshot_id")
    return schemas.IncidentDetail(
        summary=_summary_from_record(incident, now),
        scope=schemas.Scope(**scope) if scope else None,
        correlation=schemas.Correlation(
            decision=correlation.get("decision"),
            top_category=correlation.get("top_category"),
            top_score=_number(correlation.get("top_score")),
            abstain_threshold=_number(correlation.get("abstain_threshold")),
            correlation_version=correlation.get("correlation_version"),
            hypotheses=[
                schemas.Hypothesis(
                    category=item["category"],
                    hypothesis_score=item["hypothesis_score"],
                    signals=[schemas.Signal(**signal) for signal in item.get("signals") or []],
                    supporting_evidence_refs=list(item.get("supporting_evidence_refs") or []),
                )
                for item in correlation.get("hypotheses") or []
            ],
        )
        if correlation
        else None,
        evidence=_evidence(incident.get("evidence_summary")),
        evidence_pointers=incident.get("evidence_pointers"),
        narrative=schemas.Narrative(
            headline=story["headline"],
            findings=story["findings"],
            verdict=schemas.Verdict(**story["verdict"]),
            contradictions=story["contradictions"],
        ),
        diagnosis=incident.get("diagnosis"),
        remediation=_remediation(incident, recent_attempts),
        snapshot=schemas.Snapshot(
            evidence_snapshot_id=snapshot_id, snapshot_hash=incident.get("snapshot_hash")
        )
        if snapshot_id
        else None,
    )


def event_from_row(row: dict[str, Any]) -> schemas.IncidentEvent:
    return schemas.IncidentEvent(
        event_id=row["event_id"],
        event_type=row["event_type"],
        occurred_at=row["occurred_at"],
        actor_type=row["actor_type"],
        actor_id=row.get("actor_id"),
        payload=row.get("payload"),
    )
