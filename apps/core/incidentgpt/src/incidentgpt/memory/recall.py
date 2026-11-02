"""Recall (ADR-011): "seen before" for the operator, similar cases for the AI's prompt.

Two readers over the same history:

* **seen_before** is a key lookup on the rollup (`incident_patterns`, `incident_pattern_actions`), so the
  line on an active incident costs the same however many incidents have accumulated. It needs no AI and works
  in `rules` mode.
* **seen_before_as_of** computes the same numbers by an indexed aggregate over `incident_cases` restricted to
  what concluded before a moment. It is what a concluded incident, a replayed trial and the AI's prompt use, so
  nothing is ever recalled from its own future (the as-of rule). A test pins that, for a far-future moment, the
  two agree.
* **similar_cases** narrows in SQL (the categories, before the moment, same workload and confirmed first), then
  ranks a bounded candidate list by vector. The embedder is lexical, so the structured tiers carry retrieval and
  the vector only orders within them.

Whatever is recalled is data about the past, and a past case is never evidence about the present incident.
"""
from __future__ import annotations

import dataclasses
import datetime
import json
import logging
from collections.abc import Mapping, Sequence
from typing import Any

import psycopg
from psycopg.rows import dict_row

from incidentgpt import diagnosis
from incidentgpt.memory import cases
from incidentgpt.rag.embeddings import cosine_similarity

logger = logging.getLogger(__name__)

DEFAULT_CASE_LIMIT = 3
CANDIDATE_LIMIT = 50
RECENT_CASES = 3


@dataclasses.dataclass(frozen=True)
class ActionStat:
    action: str
    verified: int
    not_verified: int


@dataclasses.dataclass(frozen=True)
class CaseRef:
    case_id: str
    concluded_at: datetime.datetime
    outcome: str
    action: str | None
    workload: str
    confirmation: str
    disputed: bool


@dataclasses.dataclass(frozen=True)
class SeenBefore:
    occurrences: int  # incidents
    attempts: int  # approvals and rejections that concluded
    last_seen: datetime.datetime | None
    actions: list[ActionStat]
    average_seconds_to_resolve: float | None  # over verified attempts
    recent_cases: list[CaseRef]
    # Set when the past could not be read: a failure to recall is shown, never an empty history.
    unavailable: str | None = None


@dataclasses.dataclass(frozen=True)
class RecalledCase:
    """A past case as the AI is shown it: the facts, plus what a person has said about them."""

    case: cases.CaseRecord
    confirmation: str
    confirmed_as: str | None
    reviewed: bool
    lesson: str | None
    disputed: bool
    dispute_reason: str | None
    similarity: float
    same_workload: bool


def _build(
    occurrences: int,
    last_seen: datetime.datetime | None,
    action_rows: Sequence[Mapping[str, Any]],
    recent: list[CaseRef],
) -> SeenBefore:
    actions = [ActionStat(row["action"], int(row["verified"]), int(row["not_verified"])) for row in action_rows]
    verified = sum(stat.verified for stat in actions)
    resolve_seconds = sum(float(row["resolve_seconds_sum"] or 0) for row in action_rows)
    return SeenBefore(
        occurrences=int(occurrences),
        attempts=sum(stat.verified + stat.not_verified for stat in actions),
        last_seen=last_seen,
        actions=actions,
        average_seconds_to_resolve=(resolve_seconds / verified) if verified else None,
        recent_cases=recent,
    )


def _recent(
    cursor: psycopg.Cursor[Any],
    namespace: str,
    workload: str,
    category: str,
    as_of: datetime.datetime | None,
    since: datetime.datetime | None = None,
) -> list[CaseRef]:
    before = "AND concluded_at < %s" if as_of is not None else ""
    start = "AND concluded_at >= %s" if since is not None else ""
    params: list[Any] = [namespace, workload, category]
    if as_of is not None:
        params.append(as_of)
    if since is not None:
        params.append(since)
    params.append(RECENT_CASES)
    cursor.execute(
        f"""
        SELECT case_id, concluded_at, outcome, action, workload, confirmation, disputed
        FROM incident_cases
        WHERE namespace = %s AND workload = %s AND diagnosed_as = %s {before} {start}
        ORDER BY concluded_at DESC
        LIMIT %s
        """,
        params,
    )
    return [CaseRef(**row) for row in cursor.fetchall()]


def seen_before(conn: psycopg.Connection, *, namespace: str, workload: str, category: str) -> SeenBefore | None:
    """Everything recorded so far for this pattern, from the rollup. None when there is no history."""
    key = (namespace, workload, category)
    with conn.cursor(row_factory=dict_row) as cursor:
        cursor.execute(
            "SELECT occurrences, last_seen FROM incident_patterns "
            "WHERE namespace = %s AND workload = %s AND category = %s",
            key,
        )
        pattern = cursor.fetchone()
        if pattern is None:
            return None
        cursor.execute(
            "SELECT action, verified, not_verified, resolve_seconds_sum FROM incident_pattern_actions "
            "WHERE namespace = %s AND workload = %s AND category = %s ORDER BY action",
            key,
        )
        action_rows = cursor.fetchall()
        recent = _recent(cursor, namespace, workload, category, None)
    return _build(pattern["occurrences"], pattern["last_seen"], action_rows, recent)


def seen_before_as_of(
    conn: psycopg.Connection,
    *,
    namespace: str,
    workload: str,
    category: str,
    as_of: datetime.datetime,
    since: datetime.datetime | None = None,
) -> SeenBefore | None:
    """The same, counting only cases that concluded before `as_of`. None when there are none.

    `since` is a lower bound (inclusive): only cases that concluded at or after it count. The evaluation uses
    it to start its memory at the training slice, leaving out the earlier cases that came from known defects.
    """
    start = " AND concluded_at >= %s" if since is not None else ""
    key = (namespace, workload, category, as_of, *([since] if since is not None else []))
    with conn.cursor(row_factory=dict_row) as cursor:
        cursor.execute(
            "SELECT count(DISTINCT incident_id) AS occurrences, max(concluded_at) AS last_seen "
            "FROM incident_cases "
            f"WHERE namespace = %s AND workload = %s AND diagnosed_as = %s AND concluded_at < %s{start}",
            key,
        )
        total = cursor.fetchone()
        if total is None or not total["occurrences"]:
            return None
        cursor.execute(
            "SELECT COALESCE(action, 'none') AS action, "
            "count(*) FILTER (WHERE outcome = 'verified') AS verified, "
            "count(*) FILTER (WHERE outcome <> 'verified') AS not_verified, "
            "COALESCE(sum(time_to_resolution_s) FILTER (WHERE outcome = 'verified'), 0) AS resolve_seconds_sum "
            "FROM incident_cases "
            f"WHERE namespace = %s AND workload = %s AND diagnosed_as = %s AND concluded_at < %s{start} "
            "GROUP BY 1 ORDER BY 1",
            key,
        )
        action_rows = cursor.fetchall()
        recent = _recent(cursor, namespace, workload, category, as_of, since)
    return _build(total["occurrences"], total["last_seen"], action_rows, recent)


def recalled_from_row(
    row: Mapping[str, Any], workload: str = "", query_vector: Sequence[float] = ()
) -> RecalledCase:
    """A row of `repository.CASE_SELECT` as a RecalledCase. `workload` and `query_vector` only matter for
    ranking (the same-workload flag and the similarity); an export passes neither."""
    embedding = json.loads(row["embedding"])
    record = cases.CaseRecord(
        case_id=row["case_id"],
        incident_id=str(row["incident_id"]),
        source_event_id=row["source_event_id"],
        namespace=row["namespace"],
        workload=row["workload"],
        diagnosed_as=row["diagnosed_as"],
        diagnosis_source=row["diagnosis_source"],
        model=row["model"],
        outcome=row["outcome"],
        action=row["action"],
        detected_at=row["detected_at"],
        concluded_at=row["concluded_at"],
        time_to_first_diagnosis_s=row["time_to_first_diagnosis_s"],
        time_to_resolution_s=row["time_to_resolution_s"],
        evidence_digest=row["evidence_digest"],
        timeline=row["timeline"],
        summary=row["summary"],
        embedding=embedding,
        embedder=row["embedder"],
        schema_version=row["schema_version"],
    )
    return RecalledCase(
        case=record,
        confirmation=row["confirmation"],
        confirmed_as=row["confirmed_as"],
        reviewed=row["reviewed"],
        lesson=row["lesson"],
        disputed=row["disputed"],
        dispute_reason=row["dispute_reason"],
        similarity=cosine_similarity(list(query_vector), embedding),
        same_workload=row["workload"] == workload,
    )


def similar_cases(
    conn: psycopg.Connection,
    *,
    namespace: str,
    workload: str,
    categories: Sequence[str],
    as_of: datetime.datetime,
    query_vector: Sequence[float],
    limit: int = DEFAULT_CASE_LIMIT,
    since: datetime.datetime | None = None,
) -> list[RecalledCase]:
    """Past cases in these categories that concluded before `as_of` (and at or after `since`, if given), best first.

    Same workload before other workloads, confirmed (by the injected ground truth or a person) before
    unconfirmed, then by similarity to the query, then newest. A disputed case is still returned, labelled.
    """
    start = "AND concluded_at >= %s" if since is not None else ""
    bounds: list[Any] = [namespace, list(categories), as_of]
    if since is not None:
        bounds.append(since)
    with conn.cursor(row_factory=dict_row) as cursor:
        cursor.execute(
            f"""
            SELECT case_id, incident_id, source_event_id, namespace, workload, diagnosed_as, diagnosis_source,
                   model, outcome, action, detected_at, concluded_at, time_to_first_diagnosis_s,
                   time_to_resolution_s, evidence_digest, timeline, summary, embedding::text AS embedding,
                   embedder, schema_version, confirmation, confirmed_as, reviewed, lesson, disputed,
                   dispute_reason
            FROM incident_cases
            WHERE namespace = %s AND diagnosed_as = ANY(%s) AND concluded_at < %s {start}
            ORDER BY (workload = %s) DESC, (confirmation <> 'unconfirmed') DESC, concluded_at DESC
            LIMIT %s
            """,
            (*bounds, workload, CANDIDATE_LIMIT),
        )
        found = [recalled_from_row(row, workload, query_vector) for row in cursor.fetchall()]
    found.sort(
        key=lambda item: (
            not item.same_workload,
            item.confirmation == "unconfirmed",
            -item.similarity,
            -item.case.concluded_at.timestamp(),
        )
    )
    return found[:limit]


def _key_for(incident: Mapping[str, Any]) -> tuple[str, str, str] | None:
    """The pattern an incident belongs to: its namespace and workload, and the category it was diagnosed as.

    While the AI has not answered yet, the rules' leading category stands in, so the line appears as soon
    as the incident is scoped. Once the AI abstains, or proposes a cause outside the taxonomy, there is
    no category to recall for: a line about a cause the AI declined to name would contradict it.
    """
    scope = incident.get("scope") or {}
    namespace, workload = scope.get("namespace"), scope.get("deployment")
    if not namespace or not workload:
        return None
    eff = diagnosis.from_incident(incident)
    category = eff.category
    if category is None and eff.state == "pending":
        category = (incident.get("correlation_result") or {}).get("top_category") or None
    return (namespace, workload, category) if category else None


def seen_before_for_incident(conn: psycopg.Connection, incident: Mapping[str, Any]) -> SeenBefore | None:
    """The "seen before" line for one incident, or None when there is nothing to say.

    An active incident reads the rollup. A concluded one counts only what concluded before it was detected, so
    its own outcome is never "before". A failure to read the past comes back as an answer saying so
    (`unavailable`), not as an empty history, and cannot disturb the page that asked.
    """
    key = _key_for(incident)
    if key is None:
        return None
    namespace, workload, category = key
    try:
        with conn.transaction():  # a savepoint: a failed read must not abort the caller's transaction
            if incident.get("status") == "open":
                return seen_before(conn, namespace=namespace, workload=workload, category=category)
            return seen_before_as_of(
                conn, namespace=namespace, workload=workload, category=category, as_of=incident["detected_at"]
            )
    except Exception as error:
        logger.exception("reading the past for incident %s failed", incident.get("incident_id"))
        return SeenBefore(
            0, 0, None, [], None, [], unavailable=cases.sanitize_text(f"{type(error).__name__}: {error}")
        )
