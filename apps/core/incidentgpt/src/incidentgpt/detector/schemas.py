"""Normalized trigger shape that both sources (Watcher, Alertmanager)
are converted into before fingerprinting/dedup -- the two sources have
genuinely different native payload shapes, so normalization happens in
service.py; this is just the common shape they land in.
"""
from __future__ import annotations

import datetime
from typing import Any, Literal

from pydantic import BaseModel


class NormalizedTrigger(BaseModel):
    source: Literal["watcher", "alertmanager"]
    namespace: str
    workload: str
    failure_family: str
    reason: str | None = None
    detected_at: datetime.datetime
    raw: dict[str, Any]
