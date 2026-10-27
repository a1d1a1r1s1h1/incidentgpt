"""Persistence for the Remediation Planner's output, the Policy
Engine's verdict on it, and what a human (and Execution) then did.

`remediation_plan` is overwritten on every enrichment tick, the same
way correlation_result already is -- it is a live recommendation
against the freshest evidence, not a decision, so there is nothing to
preserve about an earlier version of it. `remediation_outcome` is only
ever written once a human has actually acted (record_rejection /
record_execution), plus once more by record_verification -- that is
the point at which "what did we do" becomes a fact worth keeping
rather than a moving recommendation.

`incident_events` gets one row per action regardless: it is the
append-only audit trail the design spec calls for, and is never
overwritten.
"""
from __future__ import annotations

import json
import uuid
from typing import Any

import psycopg

from incidentgpt.detector.repository import append_event
from incidentgpt.memory import service as memory_service

# What counts as "an attempt" for the Policy Engine's rate limit --
# every time Execution was actually invoked, regardless of whether it
# succeeded. A string of failed attempts should stop the same way a
# string of ineffective ones should.
ATTEMPT_EVENT_TYPE = "remediation_executed"


def update_remediation_plan(
    conn: psycopg.Connection,
    incident_id: uuid.UUID | str,
    plan: dict[str, Any],
) -> None:
    """Stores the plan itself, flat -- triage.pipeline_stage() reads
    this column's mere presence as "a plan exists, awaiting approval",
    so the caller must only call this with an actionable plan
    (plan['action'] is not None). The Policy Engine's verdict is
    intentionally not stored alongside it: it is cheap and pure, and
    is recomputed fresh wherever it is needed rather than cached here
    where it could go stale between ticks."""
    conn.execute(
        "UPDATE incidents SET remediation_plan = %s, updated_at = now() WHERE incident_id = %s",
        (json.dumps(plan), incident_id),
    )


def sync_plan_to_diagnosis(
    conn: psycopg.Connection,
    incident_id: uuid.UUID | str,
    plan: dict[str, Any],
) -> bool:
    """Makes the stored plan the one the effective diagnosis calls for (ADR-010), or clears it.

    Used when the AI decides, or when an unanswered incident settles to the rules: the enrichment tick no
    longer writes the plan in ai mode, so this does. A plan with an action is stored; a plan without one
    (an abstention, a cause outside the catalogue) clears any stored plan, because `triage.pipeline_stage`
    reads the column's presence as "awaiting approval". Only while nobody has acted: once an outcome is
    recorded or the status has moved on, the plan belongs to what a person did and is not touched.
    Returns whether a row changed."""
    if plan.get("action"):
        cursor = conn.execute(
            "UPDATE incidents SET remediation_plan = %s, updated_at = now() "
            "WHERE incident_id = %s AND remediation_outcome IS NULL AND status = 'open'",
            (json.dumps(plan), incident_id),
        )
    else:
        cursor = conn.execute(
            "UPDATE incidents SET remediation_plan = NULL, updated_at = now() "
            "WHERE incident_id = %s AND remediation_outcome IS NULL AND status = 'open'",
            (incident_id,),
        )
    return cursor.rowcount > 0


def count_remediation_attempts(conn: psycopg.Connection, incident_id: uuid.UUID | str) -> int:
    row = conn.execute(
        "SELECT count(*) FROM incident_events WHERE incident_id = %s AND event_type = %s",
        (incident_id, ATTEMPT_EVENT_TYPE),
    ).fetchone()
    return row[0] if row else 0


def record_rejection(
    conn: psycopg.Connection,
    incident_id: uuid.UUID | str,
    actor_id: str,
    plan: dict[str, Any],
    policy_decision: dict[str, Any],
) -> None:
    conn.execute(
        "UPDATE incidents SET status = 'rejected', remediation_plan = %s, "
        "remediation_outcome = %s, updated_at = now() WHERE incident_id = %s",
        (
            json.dumps(plan),
            json.dumps(
                {"policy_decision": policy_decision, "approval": {"decision": "rejected", "actor_id": actor_id}}
            ),
            incident_id,
        ),
    )
    append_event(
        conn, incident_id, "rejected", actor_type="human", actor_id=actor_id,
        payload={"plan": plan, "policy_decision": policy_decision},
    )
    # A rejection concludes an attempt: it becomes a case, in this same transaction (ADR-011).
    memory_service.conclude_attempt(conn, incident_id)


def record_execution(
    conn: psycopg.Connection,
    incident_id: uuid.UUID | str,
    actor_id: str,
    plan: dict[str, Any],
    policy_decision: dict[str, Any],
    outcome: dict[str, Any],
) -> None:
    """Records the approval and its outcome together -- in this
    synchronous flow, approving and executing are one human action, so
    there is no intermediate state worth persisting between them."""
    status = "remediated" if outcome.get("applied") else "remediation_failed"
    conn.execute(
        "UPDATE incidents SET status = %s, remediation_plan = %s, remediation_outcome = %s, "
        "updated_at = now() WHERE incident_id = %s",
        (
            status,
            json.dumps(plan),
            json.dumps(
                {
                    "policy_decision": policy_decision,
                    "approval": {"decision": "approved", "actor_id": actor_id},
                    "execution": outcome,
                }
            ),
            incident_id,
        ),
    )
    append_event(
        conn, incident_id, "approved", actor_type="human", actor_id=actor_id,
        payload={"plan": plan, "policy_decision": policy_decision},
    )
    append_event(conn, incident_id, ATTEMPT_EVENT_TYPE, actor_type="system", payload=outcome)
    if not outcome.get("applied"):
        # An execution that did not apply concludes the attempt. One that applied is concluded by its
        # verification, which is recorded by record_verification below.
        memory_service.conclude_attempt(conn, incident_id)


def record_verification(
    conn: psycopg.Connection,
    incident_id: uuid.UUID | str,
    verification: dict[str, Any],
) -> None:
    status = "verified" if verification.get("remediation_verified") else "verification_failed"
    conn.execute(
        "UPDATE incidents SET status = %s, "
        "remediation_outcome = COALESCE(remediation_outcome, '{}'::jsonb) || %s::jsonb, "
        "updated_at = now() WHERE incident_id = %s",
        (status, json.dumps({"verification": verification}), incident_id),
    )
    append_event(conn, incident_id, "verified", actor_type="system", payload=verification)
    memory_service.conclude_attempt(conn, incident_id)
