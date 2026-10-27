"""Reviewing a case (ADR-011): the only way a case ever changes, and always with a name on it.

A case's facts are immutable (a trigger in the database refuses to change them). What a person can add is a
judgement: what the diagnosis really was (`confirm`), that they have read the case (`mark_reviewed`), a
lesson (`set_lesson`), or that the case is wrong (`dispute`). Each changes only the review columns and appends
an `incident_events` row naming who did it. Nothing here deletes or hides a case: a disputed case stays
visible and counted, labelled, and a lesson reaches the AI only once someone has marked the case reviewed.

None of these commits; the caller does.
"""
from __future__ import annotations

from typing import Any

import psycopg

from incidentgpt.detector import repository as detector_repository
from incidentgpt.memory import cases

MAX_LESSON = 500
MAX_REASON = 200
CONFIRMATIONS = ("human", "ground_truth")


def _actor(actor: object) -> str:
    cleaned = cases.sanitize_text(actor or "", limit=80)
    if not cleaned:
        raise ValueError("a review needs an actor: who is doing this?")
    return cleaned


def _apply(
    conn: psycopg.Connection,
    case_id: str,
    event_type: str,
    actor: str,
    assignments: dict[str, Any],
    payload: dict[str, Any],
) -> None:
    # The keys are this module's own fixed review-column names, never caller input.
    sets = ", ".join(f"{column} = %s" for column in assignments)
    with conn.transaction():
        row = conn.execute(
            f"UPDATE incident_cases SET {sets} WHERE case_id = %s RETURNING incident_id",
            (*assignments.values(), case_id),
        ).fetchone()
        if row is None:
            raise LookupError(f"no such case: {case_id}")
        detector_repository.append_event(
            conn,
            row[0],
            event_type,
            actor_type="human",
            actor_id=actor,
            payload={"case_id": case_id, **payload},
        )


def confirm(
    conn: psycopg.Connection, case_id: str, category: str, *, actor: str, confirmation: str = "human"
) -> None:
    """Record what the diagnosis really was. `ground_truth` is for faults whose cause is known because they
    were injected; `human` is a person's judgement. A verified fix does not confirm a diagnosis (a restart
    clears many unrelated conditions), which is why this is a separate act."""
    who = _actor(actor)
    if confirmation not in CONFIRMATIONS:
        raise ValueError(f"confirmation must be one of {CONFIRMATIONS}, got {confirmation!r}")
    cleaned = cases.sanitize_text(category, limit=60)
    if not cleaned:
        raise ValueError("a confirmation needs a category")
    _apply(
        conn,
        case_id,
        "case_confirmed",
        who,
        {"confirmed_as": cleaned, "confirmation": confirmation},
        {"confirmed_as": cleaned, "confirmation": confirmation},
    )


def mark_reviewed(conn: psycopg.Connection, case_id: str, *, actor: str) -> None:
    _apply(conn, case_id, "case_reviewed", _actor(actor), {"reviewed": True}, {})


def set_lesson(conn: psycopg.Connection, case_id: str, text: str, *, actor: str) -> None:
    """A person's lesson from the case. Only a person writes one; it reaches the AI only once reviewed."""
    who = _actor(actor)
    lesson = cases.sanitize_text(text, limit=MAX_LESSON)
    if not lesson:
        raise ValueError("a lesson needs some text")
    _apply(conn, case_id, "case_lesson", who, {"lesson": lesson}, {"lesson": lesson})


def dispute(conn: psycopg.Connection, case_id: str, reason: str, *, actor: str) -> None:
    """Say a case is wrong. It is not removed or hidden: it stays visible, counted and labelled disputed."""
    who = _actor(actor)
    cleaned = cases.sanitize_text(reason, limit=MAX_REASON)
    if not cleaned:
        raise ValueError("a dispute needs a reason")
    _apply(
        conn,
        case_id,
        "case_disputed",
        who,
        {"disputed": True, "dispute_reason": cleaned},
        {"dispute_reason": cleaned},
    )
