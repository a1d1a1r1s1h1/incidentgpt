"""Core settles an incident the AI never answered to the rules, labelled (ADR-010).

An incident must not wait for ever for a worker that is down, out of credits or switched off. This runs in
Core's enrichment loop, in `ai` mode only. For an incident past the deadline (`AI_ANSWER_DEADLINE_SECONDS`
after convergence) it writes a `timeout` fallback; for history older than the worker's lookback it writes
`not_run`, so the pages never claim an incident is still being reasoned about when no AI was ever going to
look at it. The first write of `incidents.diagnosis` wins, so a worker that answers in the same second is not
overwritten and this loses without error.
"""
from __future__ import annotations

import datetime

from incidentgpt import diagnosis
from incidentgpt.reasoning import records, repository

# The worker's own default window (`reasoning.shadow.Settings.lookback_minutes`).
DEFAULT_LOOKBACK_MINUTES = 120


def settle_unanswered(
    conn,
    *,
    now: datetime.datetime,
    lookback_minutes: int = DEFAULT_LOOKBACK_MINUTES,
    limit: int = 50,
) -> int:
    """Write the labelled fallback for every unanswered incident past its deadline. Returns how many this
    call settled. The caller commits."""
    if diagnosis.diagnosis_mode() != "ai":
        return 0
    deadline = diagnosis.AI_ANSWER_DEADLINE_SECONDS
    rows = repository.list_unanswered(
        conn,
        now=now,
        deadline_seconds=deadline,
        lookback_minutes=lookback_minutes,
        converged_ticks=diagnosis.CONVERGED_TICKS,
        limit=limit,
    )
    horizon = datetime.timedelta(minutes=lookback_minutes, seconds=deadline)
    settled = 0
    for row in rows:
        reason: diagnosis.FallbackReason = "not_run" if now - row["detected_at"] > horizon else "timeout"
        rules_category = (row.get("correlation_result") or {}).get("top_category")
        record = records.fallback_record(reason, rules_category=rules_category, now=now)
        plan = records.plan_for(record, row.get("scope"), row.get("evidence_summary"))
        if repository.record_ai_diagnosis(conn, row["incident_id"], record, plan):
            settled += 1
    return settled
