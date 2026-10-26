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
import uuid
from collections.abc import Iterator

import psycopg
import pytest
from psycopg.conninfo import make_conninfo

ADMIN_URL_ENV = "INCIDENTGPT_TEST_ADMIN_URL"
MIGRATIONS = pathlib.Path(__file__).resolve().parents[4] / "infra" / "postgres" / "migrations"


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
