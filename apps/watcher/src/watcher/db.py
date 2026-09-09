"""Postgres persistence for k8s_resource_events rows."""
from __future__ import annotations

import json
import os
from typing import Any

import psycopg

_INSERT_SQL = """
    INSERT INTO k8s_resource_events
        ("timestamp", resource_kind, namespace, resource_name, resource_uid,
         event_type, reason, observed_state, resource_version)
    VALUES (%(timestamp)s, %(resource_kind)s, %(namespace)s, %(resource_name)s,
            %(resource_uid)s, %(event_type)s, %(reason)s, %(observed_state)s,
            %(resource_version)s)
"""


def get_connection() -> psycopg.Connection:
    return psycopg.connect(os.environ["DATABASE_URL"], autocommit=True)


def insert_row(conn: psycopg.Connection, row: dict[str, Any]) -> None:
    params = dict(row)
    params["observed_state"] = json.dumps(params["observed_state"])
    conn.execute(_INSERT_SQL, params)
