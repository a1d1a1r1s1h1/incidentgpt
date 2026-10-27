"""The scratch-database fixture itself: a fresh Postgres database with every migration applied.

These tests need a real Postgres (pgvector image), so they are skipped unless
INCIDENTGPT_TEST_ADMIN_URL is set (CI sets it; locally point it at a throwaway container, never at the
live `incidentgpt` database).
"""
from __future__ import annotations

import pytest

pytestmark = pytest.mark.db


def test_scratch_db_applies_migrations(scratch_db):
    row = scratch_db.execute("SELECT to_regclass('incidents'), to_regclass('incident_events')").fetchone()
    assert row[0] is not None
    assert row[1] is not None


def test_scratch_db_is_a_separate_database_per_test(scratch_db):
    name = scratch_db.execute("SELECT current_database()").fetchone()[0]
    assert name.startswith("incidentgpt_test_")
    assert name != "incidentgpt"
