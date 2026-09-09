"""Persistence for correlation results."""
from __future__ import annotations

import json
import uuid
from typing import Any

import psycopg


def update_correlation(
    conn: psycopg.Connection,
    incident_id: uuid.UUID | str,
    correlation_result: dict[str, Any],
) -> None:
    conn.execute(
        "UPDATE incidents SET correlation_result = %s, updated_at = now() "
        "WHERE incident_id = %s",
        (json.dumps(correlation_result), incident_id),
    )
