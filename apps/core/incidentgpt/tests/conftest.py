"""Shared fixtures.

`scratch_db` gives a test its own Postgres database with every migration applied, then drops it. It needs a
real server with the pgvector extension (the `pgvector/pgvector:pg16` image the cluster runs): point
INCIDENTGPT_TEST_ADMIN_URL at a throwaway one. Without it the fixture skips, so the plain `pytest` run on a
machine with no Postgres is unchanged. Only databases this fixture created (`incidentgpt_test_<8 hex>`) are
ever dropped.
"""
from __future__ import annotations

import os
import pathlib
import types
import uuid
from collections.abc import Iterator

import psycopg
import pytest
from incidentgpt.api.v1 import router as v1_router
from incidentgpt.context import enrichment
from incidentgpt.reasoning import prompt, shadow
from incidentgpt.remediation import repository as remediation_repository
from psycopg.conninfo import make_conninfo

# The worker's real recall, captured before any test replaces it with the inert stand-in below.
REAL_RECALL_CASE_CONTEXT = shadow.recall_case_context

ADMIN_URL_ENV = "INCIDENTGPT_TEST_ADMIN_URL"
MIGRATIONS = pathlib.Path(__file__).resolve().parents[4] / "infra" / "postgres" / "migrations"


@pytest.fixture(autouse=True)
def incident_memory_stand_in(monkeypatch):
    """The outcome writers and the enrichment loop hand their work to the incident memory (ADR-011), which
    needs a real database. The many tests that drive them with a recording stand-in for the connection would
    otherwise see the memory's own statements and events. They get this inert stand-in instead; a test of the
    real thing says so (`monkeypatch.setattr(remediation_repository, "memory_service", service)`)."""
    inert = types.SimpleNamespace(conclude_attempt=lambda *a, **k: False, reconcile=lambda *a, **k: 0)
    monkeypatch.setattr(remediation_repository, "memory_service", inert)
    monkeypatch.setattr(enrichment, "memory_service", inert)
    # The worker recalls the past before each model call; with a recording connection that would only fail.
    monkeypatch.setattr(
        shadow, "recall_case_context", lambda conn, incident: prompt.CaseContext("", (), None, None, 0)
    )
    # The incident-detail route recalls the past with its connection (a test double there): inert, too.
    monkeypatch.setattr(
        v1_router, "memory_recall", types.SimpleNamespace(seen_before_for_incident=lambda conn, incident: None)
    )


@pytest.fixture
def real_recall_case_context():
    """The worker's real `recall_case_context`, for the tests of it (every other test gets the stand-in)."""
    return REAL_RECALL_CASE_CONTEXT


@pytest.fixture
def scratch_db() -> Iterator[psycopg.Connection]:
    admin_url = os.environ.get(ADMIN_URL_ENV)
    if not admin_url:
        pytest.skip(f"{ADMIN_URL_ENV} is not set (no scratch Postgres)")
    name = f"incidentgpt_test_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(admin_url, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
    try:
        with psycopg.connect(make_conninfo(admin_url, dbname=name)) as conn:
            for path in sorted(MIGRATIONS.glob("*.sql")):
                conn.execute(path.read_text(encoding="utf-8"))
            conn.commit()
            yield conn
    finally:
        with psycopg.connect(admin_url, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
