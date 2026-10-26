"""Core settles an incident the AI never answered to the rules, labelled (ADR-010).

An incident must not wait for ever for a worker that is down, out of credits or off. Past the deadline
(120 s after convergence) Core writes a labelled fallback to the rules; for history older than the worker's
lookback it writes `not_run`, so the pages never claim an incident is still being reasoned about when no AI
was ever going to look at it.
"""
from __future__ import annotations

import datetime
import uuid

import pytest
from incidentgpt import diagnosis, diagnosis_settle
from incidentgpt.context import enrichment
from incidentgpt.reasoning import repository

NOW = datetime.datetime(2026, 10, 26, 20, 0, tzinfo=datetime.UTC)
SCOPE = {"namespace": "demo", "pod": "payment-abc", "deployment": "payment"}
RULES_NAMED = {"decision": "candidate", "top_category": "memory_exhaustion", "top_score": 0.77}
RULES_ABSTAINED = {"decision": "no_diagnosis", "top_category": None, "top_score": 0.1}


def unanswered(minutes_old: float, correlation=RULES_NAMED) -> dict:
    return {
        "incident_id": uuid.uuid4(),
        "scope": SCOPE,
        "evidence_summary": {},
        "correlation_result": correlation,
        "detected_at": NOW - datetime.timedelta(minutes=minutes_old),
        "enrichment_ticks": 4,
    }


@pytest.fixture
def ai_mode(monkeypatch):
    monkeypatch.setenv(diagnosis.MODE_ENV, "ai")


def _settle(monkeypatch, rows, *, recorded=True):
    asked: dict = {}
    written: list = []

    def unanswered_rows(conn, **kwargs):
        asked.update(kwargs)
        return rows

    def write(conn, incident_id, record, plan):
        written.append((incident_id, record, plan))
        return recorded

    monkeypatch.setattr(repository, "list_unanswered", unanswered_rows)
    monkeypatch.setattr(repository, "record_ai_diagnosis", write)
    count = diagnosis_settle.settle_unanswered(object(), now=NOW)
    return count, written, asked


def test_settle_writes_timeout_fallback_after_deadline(ai_mode, monkeypatch):
    row = unanswered(10)
    count, written, _ = _settle(monkeypatch, [row])
    assert count == 1
    ((incident_id, record, _plan),) = written
    assert incident_id == row["incident_id"]
    assert (record["status"], record["fallback_reason"], record["category"]) == (
        "fallback", "timeout", "memory_exhaustion"
    )
    assert record["generated_at"] == NOW.isoformat()


def test_settle_marks_history_older_than_the_lookback_as_not_run(ai_mode, monkeypatch):
    # The lookback is 120 minutes and the deadline 2: an incident from six hours ago was never going to be
    # looked at by an AI that had only just been switched on.
    _, written, _ = _settle(monkeypatch, [unanswered(6 * 60)])
    ((_, record, _),) = written
    assert record["fallback_reason"] == "not_run"


def test_settle_plans_from_the_rules_category(ai_mode, monkeypatch):
    _, written, _ = _settle(monkeypatch, [unanswered(10), unanswered(10, correlation=RULES_ABSTAINED)])
    assert [plan["action"] for _, _, plan in written] == ["restart_pod", None]
    assert written[1][1]["category"] is None


def test_settle_counts_only_the_writes_that_won(ai_mode, monkeypatch):
    # A worker answered between the read and the write: first write wins, and that is not an error.
    count, written, _ = _settle(monkeypatch, [unanswered(10)], recorded=False)
    assert count == 0 and len(written) == 1


def test_settle_asks_for_the_documented_deadline_and_lookback(ai_mode, monkeypatch):
    _, _, asked = _settle(monkeypatch, [])
    assert asked["deadline_seconds"] == diagnosis.AI_ANSWER_DEADLINE_SECONDS == 120
    assert asked["converged_ticks"] == diagnosis.CONVERGED_TICKS == 4
    assert asked["lookback_minutes"] == 120 and asked["now"] == NOW


def test_settle_noop_in_rules_mode(monkeypatch):
    monkeypatch.delenv(diagnosis.MODE_ENV, raising=False)
    monkeypatch.setattr(repository, "list_unanswered", lambda *a, **k: pytest.fail("queried in rules mode"))
    assert diagnosis_settle.settle_unanswered(object(), now=NOW) == 0


# --- the enrichment loop runs it ---------------------------------------------------------------------


class _Connection:
    closed = False

    def __init__(self):
        self.commits = 0
        self.rollbacks = 0

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        pass


class _Stop(Exception):
    pass


def _loop(monkeypatch, settle, cycles=2):
    calls: list[str] = []
    conn = _Connection()
    remaining = {"n": cycles}

    def sleep(_seconds):
        remaining["n"] -= 1
        if remaining["n"] <= 0:
            raise _Stop

    monkeypatch.setattr(enrichment.time, "sleep", sleep)
    monkeypatch.setattr(enrichment, "process_due_enrichments", lambda clients, conn: calls.append("enrich"))
    monkeypatch.setattr(
        enrichment.diagnosis_settle, "settle_unanswered", lambda conn, now: calls.append("settle") or settle()
    )
    with pytest.raises(_Stop):
        enrichment.worker_loop(clients=object(), connection_factory=lambda: conn)
    return calls, conn


def test_the_enrichment_loop_settles_after_each_pass(monkeypatch):
    calls, conn = _loop(monkeypatch, lambda: 0)
    assert calls == ["enrich", "settle", "enrich", "settle"]
    assert conn.commits == 2


def test_a_failing_settle_does_not_stop_enrichment(monkeypatch):
    def boom():
        raise RuntimeError("settle blew up")

    calls, conn = _loop(monkeypatch, boom)
    assert calls == ["enrich", "settle", "enrich", "settle"]  # enrichment carried on
    assert conn.rollbacks == 2
