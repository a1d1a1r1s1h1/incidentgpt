"""The incident-memory tables (ADR-011, migration 0004), against a real Postgres.

What is pinned here is the integrity the ADR promises: a case's facts cannot be changed or deleted by the
application, configuration or a casual statement; only the review columns can change; one concluding event
yields one case; and there is no switch anywhere that turns recording off.
"""
from __future__ import annotations

import datetime
import pathlib

import psycopg
import pytest
from psycopg.types.json import Jsonb

pytestmark = pytest.mark.db

ROOT = pathlib.Path(__file__).resolve().parents[4]
NOW = datetime.datetime(2026, 10, 26, 20, 0, tzinfo=datetime.UTC)
ZERO_VECTOR = "[" + ",".join(["0"] * 256) + "]"


def concluded_incident(conn):
    """An incident with one concluding event, as a case's foreign keys need."""
    incident_id = conn.execute(
        "INSERT INTO incidents (status, detected_at, fingerprint) "
        "VALUES ('verified', %s, 'demo:payment-abc:memory_exhaustion:1') RETURNING incident_id",
        (NOW,),
    ).fetchone()[0]
    event_id = conn.execute(
        "INSERT INTO incident_events (incident_id, event_type, actor_type) "
        "VALUES (%s, 'verified', 'system') RETURNING event_id",
        (incident_id,),
    ).fetchone()[0]
    conn.commit()
    return incident_id, event_id


def insert_case(conn, incident_id, event_id, **overrides):
    values = {
        "case_id": f"{incident_id}:{event_id}",
        "namespace": "demo",
        "workload": "payment",
        "diagnosed_as": "memory_exhaustion",
        "diagnosis_source": "rules",
        "model": None,
        "outcome": "verified",
        "action": "restart_pod",
        "time_to_first_diagnosis_s": 130.0,
        "time_to_resolution_s": 190.0,
        "summary": "payment: memory_exhaustion (rules); action restart_pod; outcome verified.",
        "embedder": "hashing-v1",
    }
    values.update(overrides)
    conn.execute(
        "INSERT INTO incident_cases (case_id, incident_id, source_event_id, namespace, workload, "
        "diagnosed_as, diagnosis_source, model, outcome, action, detected_at, concluded_at, "
        "time_to_first_diagnosis_s, time_to_resolution_s, evidence_digest, timeline, summary, embedding, "
        "embedder) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::vector, %s)",
        (
            values["case_id"], incident_id, event_id, values["namespace"], values["workload"],
            values["diagnosed_as"], values["diagnosis_source"], values["model"], values["outcome"],
            values["action"], NOW, NOW + datetime.timedelta(seconds=190),
            values["time_to_first_diagnosis_s"], values["time_to_resolution_s"],
            Jsonb({"oom_killed_count": 5}), Jsonb([{"type": "verified", "at": NOW.isoformat()}]),
            values["summary"], ZERO_VECTOR, values["embedder"],
        ),
    )
    conn.commit()
    return values["case_id"]


def rejected(conn, sql, params=()):
    """Run a statement that must be refused; returns the error and leaves the connection usable."""
    with pytest.raises(psycopg.Error) as info:
        conn.execute(sql, params)
    conn.rollback()
    return info.value


# --- shape ------------------------------------------------------------------------------------------


def test_tables_and_extension_exist(scratch_db):
    extensions = {row[0] for row in scratch_db.execute("SELECT extname FROM pg_extension").fetchall()}
    assert "vector" in extensions
    for table in ("incident_cases", "incident_patterns", "incident_pattern_actions"):
        assert scratch_db.execute("SELECT to_regclass(%s)", (table,)).fetchone()[0] is not None, table


def test_a_case_round_trips(scratch_db):
    incident_id, event_id = concluded_incident(scratch_db)
    case_id = insert_case(scratch_db, incident_id, event_id)
    row = scratch_db.execute(
        "SELECT outcome, confirmation, reviewed, disputed, schema_version FROM incident_cases WHERE case_id = %s",
        (case_id,),
    ).fetchone()
    assert row == ("verified", "unconfirmed", False, False, 1)


# --- constraints ------------------------------------------------------------------------------------


def test_duplicate_source_event_is_rejected(scratch_db):
    incident_id, event_id = concluded_incident(scratch_db)
    insert_case(scratch_db, incident_id, event_id)
    error = rejected(
        scratch_db,
        "INSERT INTO incident_cases (case_id, incident_id, source_event_id, namespace, workload, "
        "diagnosis_source, outcome, detected_at, concluded_at, evidence_digest, timeline, summary, "
        "embedding, embedder) VALUES ('another-id', %s, %s, 'demo', 'payment', 'rules', 'verified', %s, %s, "
        "'{}', '[]', 's', %s::vector, 'hashing-v1')",
        (incident_id, event_id, NOW, NOW, ZERO_VECTOR),
    )
    assert isinstance(error, psycopg.errors.UniqueViolation)


@pytest.mark.parametrize("overrides", [{"outcome": "resolved"}, {"diagnosis_source": "model"}])
def test_check_constraints_reject_unknown_values_on_insert(scratch_db, overrides):
    # `resolved` is deliberately not an outcome: nothing in the pipeline verifies an old incident was fixed.
    incident_id, event_id = concluded_incident(scratch_db)
    with pytest.raises(psycopg.errors.CheckViolation):
        insert_case(scratch_db, incident_id, event_id, **overrides)
    scratch_db.rollback()


def test_confirmation_must_be_a_known_provenance(scratch_db):
    incident_id, event_id = concluded_incident(scratch_db)
    case_id = insert_case(scratch_db, incident_id, event_id)
    error = rejected(scratch_db, "UPDATE incident_cases SET confirmation = 'maybe' WHERE case_id = %s", (case_id,))
    assert isinstance(error, psycopg.errors.CheckViolation)


# --- immutability -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "assignment, value",
    [
        ("outcome = %s", "rejected"),
        ("action = %s", "scale_replicas"),
        ("diagnosed_as = %s", "cpu_throttling"),
        ("summary = %s", "rewritten"),
        ("workload = %s", "checkout"),
        ("time_to_resolution_s = %s", 1.0),
    ],
)
def test_fact_column_update_is_rejected(scratch_db, assignment, value):
    incident_id, event_id = concluded_incident(scratch_db)
    case_id = insert_case(scratch_db, incident_id, event_id)
    error = rejected(scratch_db, f"UPDATE incident_cases SET {assignment} WHERE case_id = %s", (value, case_id))
    assert "only review columns may change" in str(error)


def test_review_column_update_is_allowed(scratch_db):
    incident_id, event_id = concluded_incident(scratch_db)
    case_id = insert_case(scratch_db, incident_id, event_id)
    scratch_db.execute(
        "UPDATE incident_cases SET confirmed_as = 'memory_exhaustion', confirmation = 'human', reviewed = true, "
        "lesson = 'Restart cleared it.', disputed = true, dispute_reason = 'wrong workload' WHERE case_id = %s",
        (case_id,),
    )
    scratch_db.commit()
    row = scratch_db.execute(
        "SELECT confirmed_as, confirmation, reviewed, lesson, disputed, dispute_reason, outcome "
        "FROM incident_cases WHERE case_id = %s",
        (case_id,),
    ).fetchone()
    assert row == ("memory_exhaustion", "human", True, "Restart cleared it.", True, "wrong workload", "verified")


def test_delete_is_rejected(scratch_db):
    incident_id, event_id = concluded_incident(scratch_db)
    case_id = insert_case(scratch_db, incident_id, event_id)
    error = rejected(scratch_db, "DELETE FROM incident_cases WHERE case_id = %s", (case_id,))
    assert "never deleted" in str(error)
    assert scratch_db.execute("SELECT count(*) FROM incident_cases").fetchone()[0] == 1


def test_truncate_is_rejected(scratch_db):
    incident_id, event_id = concluded_incident(scratch_db)
    insert_case(scratch_db, incident_id, event_id)
    error = rejected(scratch_db, "TRUNCATE incident_cases")
    assert "never deleted" in str(error)
    assert scratch_db.execute("SELECT count(*) FROM incident_cases").fetchone()[0] == 1


def test_concluding_events_have_a_partial_index(scratch_db):
    definition = scratch_db.execute(
        "SELECT indexdef FROM pg_indexes WHERE indexname = 'idx_incident_events_concluding'"
    ).fetchone()
    assert definition is not None and "WHERE" in definition[0]


# --- no switch --------------------------------------------------------------------------------------


def test_no_case_library_env_var_anywhere():
    # Recording and recall cannot be turned off by a setting (ADR-011). The name is built here so that this
    # file does not match itself.
    name = "INCIDENTGPT_CASE" + "_LIBRARY"
    suffixes = {".py", ".ps1", ".sh", ".yaml", ".yml", ".sql", ".json", ".toml", ".cfg", ".env"}
    offenders = [
        str(path.relative_to(ROOT))
        for folder in ("apps", "scripts", "infra")
        for path in (ROOT / folder).rglob("*")
        if path.is_file()
        and path.suffix in suffixes
        and not {".venv", "node_modules", "__pycache__"} & set(path.parts)
        and name in path.read_text(encoding="utf-8", errors="ignore")
    ]
    assert offenders == []
