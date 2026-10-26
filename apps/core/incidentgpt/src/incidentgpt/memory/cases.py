"""A concluded attempt as a case (ADR-011). Pure: the incident and its audit trail in, a record out.

A case is a set of facts, and the facts come from the database and the event trail. No model writes one, and
nothing raw goes in: no log lines, environment variables or tokens, only feature values, event types and times.
Text that did come from evidence (a workload name, a feature's string value) is cleaned and capped, because a
case is later put in front of a model and must not be a way to smuggle instructions or control characters in.

One case per concluding attempt, not per incident: an approval can fail and be retried (`approve` is not gated
on status), and the facts of a case are immutable, so each attempt that concluded is its own row.
"""
from __future__ import annotations

import dataclasses
import datetime
import unicodedata
from collections.abc import Mapping, Sequence
from typing import Any

from incidentgpt import diagnosis
from incidentgpt.rag.embeddings import EmbeddingProvider

UNDIAGNOSED = "undiagnosed"
EMBEDDER = "hashing-v1"
SCHEMA_VERSION = 1
MAX_TEXT = 200
MAX_FEATURES = 40
MAX_TIMELINE = 60


def sanitize_text(value: object, *, limit: int = MAX_TEXT) -> str:
    """Printable, single-spaced and at most `limit` characters.

    Control, format (zero-width, bidirectional overrides), surrogate and private-use characters become a
    space; runs of whitespace collapse; an over-long text is cut and marked with an ellipsis. This bounds and
    cleans. It does not judge: an instruction-like sentence comes through unchanged, and it is the prompt
    that says case text is history, not instructions.
    """
    cleaned = "".join(
        ch if ch == " " or not unicodedata.category(ch).startswith("C") else " " for ch in str(value)
    )
    text = " ".join(cleaned.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


@dataclasses.dataclass(frozen=True)
class CaseRecord:
    case_id: str
    incident_id: str
    source_event_id: int
    namespace: str
    workload: str
    diagnosed_as: str | None
    diagnosis_source: str
    model: str | None
    outcome: str
    action: str | None
    detected_at: datetime.datetime
    concluded_at: datetime.datetime
    time_to_first_diagnosis_s: float | None
    time_to_resolution_s: float | None
    evidence_digest: dict[str, Any]
    timeline: list[dict[str, str]]
    summary: str
    embedding: list[float]
    embedder: str
    schema_version: int = SCHEMA_VERSION


def concluding_events(events: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """The events that conclude an attempt: a rejection, a verification (passed or not), and an execution that
    did not apply. An execution that applied is not a conclusion: its verification is."""
    concluding = []
    for entry in events:
        event_type = entry.get("event_type")
        payload = entry.get("payload") or {}
        if event_type in ("rejected", "verified") or (
            event_type == "remediation_executed" and not payload.get("applied")
        ):
            concluding.append(entry)
    return concluding


def _outcome(source_event: Mapping[str, Any]) -> str:
    payload = source_event.get("payload") or {}
    event_type = source_event.get("event_type")
    if event_type == "rejected":
        return "rejected"
    if event_type == "remediation_executed":
        return "remediation_failed"
    return "verified" if payload.get("remediation_verified") else "verification_failed"


def _action(incident: Mapping[str, Any], source_event: Mapping[str, Any], outcome: str) -> str | None:
    if outcome == "rejected":
        return None  # a rejected plan is not an action that was taken
    if source_event.get("event_type") == "remediation_executed":
        return (source_event.get("payload") or {}).get("action")
    execution = (incident.get("remediation_outcome") or {}).get("execution") or {}
    return execution.get("action") or (incident.get("remediation_plan") or {}).get("action")


def _seconds(start: datetime.datetime, end: datetime.datetime | None) -> float | None:
    if end is None:
        return None
    seconds = (end - start).total_seconds()
    return round(seconds, 3) if seconds >= 0 else None


def _first_diagnosis_at(
    eff: diagnosis.EffectiveDiagnosis, events: Sequence[Mapping[str, Any]]
) -> datetime.datetime | None:
    """When the diagnosis as shown appeared: the AI's own timestamp, else the last `correlated` event."""
    if eff.source == "ai" and eff.generated_at:
        try:
            return datetime.datetime.fromisoformat(eff.generated_at)
        except ValueError:
            return None
    times = [entry["occurred_at"] for entry in events if entry.get("event_type") == "correlated"]
    return max(times) if times else None


def _digest(evidence_summary: Mapping[str, Any] | None) -> dict[str, Any]:
    """Feature name to value for the features that fired. Values only: a feature's references, detail and any
    raw text behind it stay in the evidence snapshot, not in a case."""
    digest: dict[str, Any] = {}
    for name, feature in sorted((evidence_summary or {}).items()):
        value = (feature or {}).get("value") if isinstance(feature, Mapping) else feature
        if value in (None, False, 0, "", [], {}):
            continue
        if isinstance(value, bool):
            kept: Any = value
        elif isinstance(value, (int, float)):
            kept = round(value, 4) if isinstance(value, float) else value
        else:
            kept = sanitize_text(value)
        digest[sanitize_text(name, limit=60)] = kept
        if len(digest) >= MAX_FEATURES:
            break
    return digest


def _embedding_text(summary: str, digest: Mapping[str, Any]) -> str:
    return " ".join([summary, *(f"{name} {value}" for name, value in sorted(digest.items()))])


def build_case(
    incident: Mapping[str, Any],
    events: Sequence[Mapping[str, Any]],
    source_event: Mapping[str, Any],
    *,
    embedder: EmbeddingProvider,
) -> CaseRecord:
    # "rules" mode on purpose: the case records what the incident's diagnosis actually was (an AI record if
    # one was written, the rules' conclusion otherwise), whatever mode Core happens to be in right now.
    eff = diagnosis.from_incident(incident, mode="rules")
    scope = incident.get("scope") or {}
    fingerprint = str(incident.get("fingerprint") or "").split(":")
    namespace = scope.get("namespace") or (fingerprint[0] if fingerprint[0] else "unknown")
    workload = (
        scope.get("deployment")
        or scope.get("pod")
        or (fingerprint[1] if len(fingerprint) > 1 and fingerprint[1] else "unknown")
    )
    outcome = _outcome(source_event)
    action = _action(incident, source_event, outcome)
    detected_at = incident["detected_at"]
    concluded_at = source_event["occurred_at"]
    source_event_id = int(source_event["event_id"])
    incident_id = str(incident["incident_id"])

    namespace, workload = sanitize_text(namespace, limit=80), sanitize_text(workload, limit=80)
    summary = (
        f"{workload}: {eff.category or 'no diagnosis'} ({eff.source}); "
        f"action {action or 'none'}; outcome {outcome}."
    )
    digest = _digest(incident.get("evidence_summary"))
    timeline = [
        {"type": sanitize_text(entry["event_type"], limit=60), "at": entry["occurred_at"].isoformat()}
        for entry in events
        if int(entry["event_id"]) <= source_event_id
    ][:MAX_TIMELINE]
    return CaseRecord(
        case_id=f"{incident_id}:{source_event_id}",
        incident_id=incident_id,
        source_event_id=source_event_id,
        namespace=namespace,
        workload=workload,
        diagnosed_as=eff.category,
        diagnosis_source=eff.source,
        model=eff.model,
        outcome=outcome,
        action=sanitize_text(action, limit=60) if action else None,
        detected_at=detected_at,
        concluded_at=concluded_at,
        time_to_first_diagnosis_s=_seconds(detected_at, _first_diagnosis_at(eff, events)),
        time_to_resolution_s=_seconds(detected_at, concluded_at) if outcome == "verified" else None,
        evidence_digest=digest,
        timeline=timeline,
        summary=summary,
        embedding=embedder.embed(_embedding_text(summary, digest)),
        # Recorded from the embedder that made the vector, so swapping the embedder later is a re-embed
        # job that can tell old rows from new.
        embedder=embedder.name,
    )
