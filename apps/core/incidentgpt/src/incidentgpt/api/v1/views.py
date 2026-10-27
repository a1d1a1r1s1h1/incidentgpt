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

from incidentgpt import diagnosis as effective
from incidentgpt import narrative, pipeline, triage
from incidentgpt.api.v1 import schemas
from incidentgpt.memory import recall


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
            "diagnosis": row.get("ai_diagnosis"),
            "correlation_result": {"decision": row["decision"]} if row.get("decision") else None,
            "evidence_summary": None,
            "enrichment_ticks": row.get("enrichment_ticks") or 0,
        }
    )


def summary_from_row(row: dict[str, Any], *, state: str, aged_out: bool) -> schemas.IncidentSummary:
    """One entry of detector.repository.list_incidents (optionally
    collapsed by triage.deduplicate_incidents)."""
    decision = row.get("decision")
    eff = effective.from_row(row)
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
        diagnosis_state=eff.state,
        diagnosis_category=eff.category,
        diagnosis_source=eff.source,
        diagnosis_label=eff.label,
    )


def _summary_from_record(incident: dict[str, Any], now: datetime.datetime) -> schemas.IncidentSummary:
    correlation = incident.get("correlation_result") or {}
    scope = incident.get("scope") or {}
    active, past = triage.partition_incidents(
        [{"status": incident.get("status"), "detected_at": incident["detected_at"]}], now=now
    )
    decision = correlation.get("decision")
    eff = effective.from_incident(incident)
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
        diagnosis_state=eff.state,
        diagnosis_category=eff.category,
        diagnosis_source=eff.source,
        diagnosis_label=eff.label,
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


def _strings(value: Any) -> list[str]:
    return [str(item) for item in value] if isinstance(value, list) else []


def _when(value: Any) -> datetime.datetime | None:
    try:
        return datetime.datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None


def _shadow(event: dict[str, Any] | None) -> schemas.ShadowReasoning | None:
    """The newest `reasoning_shadow` event as the API shows it, or None.

    Tolerant on purpose: a model may leave a field out or add one, and that must not break the
    incident page. Only fields the API declares are read; anything else is ignored.
    """
    if not event:
        return None
    payload = event.get("payload") or {}
    result = payload.get("result") or {}
    provider = result.get("provider") or {}
    grounding = result.get("grounding") or {}
    retrieval = result.get("retrieval")
    needs_more_data = result.get("needs_more_data")
    calls = result.get("evidence_calls")
    return schemas.ShadowReasoning(
        mode="shadow",
        configuration=payload.get("configuration"),
        generated_at=_when(payload.get("generated_at")) or event.get("occurred_at"),
        duration_seconds=_number(payload.get("duration_seconds")),
        provider=provider.get("name"),
        model=provider.get("model"),
        prompt_version=result.get("prompt_version"),
        decision=result.get("decision"),
        selected_hypothesis=result.get("selected_hypothesis"),
        alternative_hypothesis=result.get("alternative_hypothesis"),
        reasoning_confidence=_number(result.get("reasoning_confidence")),
        needs_more_data=needs_more_data if isinstance(needs_more_data, bool) else None,
        rationale=result.get("rationale"),
        supporting_evidence=_strings(result.get("supporting_evidence")),
        contradictory_evidence=_strings(result.get("contradictory_evidence")),
        grounded=grounding.get("grounded") if isinstance(grounding.get("grounded"), bool) else None,
        grounding_problems=_strings(grounding.get("problems")),
        evidence_calls=calls if isinstance(calls, int) and not isinstance(calls, bool) else None,
        retrieval=schemas.ShadowRetrieval(
            enabled=bool(retrieval.get("enabled")),
            error=bool(retrieval.get("error")),
            categories=_strings(retrieval.get("categories")),
            chunk_ids=_strings(retrieval.get("chunk_ids")),
            knowledge_versions=_strings(retrieval.get("knowledge_versions")),
        )
        if isinstance(retrieval, dict)
        else None,
    )


def _effective_view(eff: effective.EffectiveDiagnosis) -> schemas.EffectiveDiagnosisView:
    return schemas.EffectiveDiagnosisView(
        state=eff.state,
        source=eff.source,
        label=eff.label,
        category=eff.category,
        proposed_cause=eff.proposed_cause,
        explanation=eff.explanation,
        confidence=eff.confidence,
        model=eff.model,
        grounded=eff.grounded,
        fallback_reason=eff.fallback_reason,
        similar_cases=list(eff.similar_cases),
        cases_unavailable=eff.cases_unavailable,
        generated_at=_when(eff.generated_at),
    )


def _seen_before_view(seen: recall.SeenBefore | None) -> schemas.SeenBefore | None:
    if seen is None:
        return None
    return schemas.SeenBefore(
        occurrences=seen.occurrences,
        attempts=seen.attempts,
        last_seen=seen.last_seen,
        actions=[
            schemas.ActionStat(action=a.action, verified=a.verified, not_verified=a.not_verified)
            for a in seen.actions
        ],
        average_seconds_to_resolve=seen.average_seconds_to_resolve,
        recent_cases=[
            schemas.CaseRef(
                case_id=c.case_id,
                concluded_at=c.concluded_at,
                outcome=c.outcome,
                action=c.action,
                workload=c.workload,
                confirmation=c.confirmation,
                disputed=c.disputed,
            )
            for c in seen.recent_cases
        ],
        unavailable=seen.unavailable,
    )


def detail_from_record(
    incident: dict[str, Any],
    *,
    now: datetime.datetime,
    recent_attempts: int = 0,
    shadow: dict[str, Any] | None = None,
    seen_before: recall.SeenBefore | None = None,
) -> schemas.IncidentDetail:
    """The full record detector.repository.get_incident returns.

    `recent_attempts` is how many remediation attempts were already recorded for
    this incident (the policy engine's rate limit reads it), `shadow` is the
    newest `reasoning_shadow` event row, if any, and `seen_before` is what the
    incident memory recalls for it (ADR-011); the caller holds the database
    connection, so it supplies all three.
    """
    scope = incident.get("scope")
    correlation = incident.get("correlation_result")
    eff = effective.from_incident(incident)
    story = narrative.summarise(scope, incident.get("evidence_summary"), correlation, eff)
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
        effective_diagnosis=_effective_view(eff),
        remediation=_remediation(incident, recent_attempts),
        shadow=_shadow(shadow),
        snapshot=schemas.Snapshot(
            evidence_snapshot_id=snapshot_id, snapshot_hash=incident.get("snapshot_hash")
        )
        if snapshot_id
        else None,
        seen_before=_seen_before_view(seen_before),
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
