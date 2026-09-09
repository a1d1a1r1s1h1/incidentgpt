"""Raw evidence container for one context build.

Raw source payloads are deliberately kept separate from the evidence
summary: the summary carries only extracted features plus
`evidence_refs` pointing back at these payloads, so the summary stays
small enough to sit in a Postgres row while the bulky raw data lives
in the source stores (and, once frozen, in an Evidence Snapshot).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class RawEvidence:
    # Prometheus range results, keyed by query name (`prometheus:<name>`
    # is the corresponding evidence_ref).
    metrics: dict[str, Any] = field(default_factory=dict)
    # Loki range results, keyed by query name (`loki:<name>`).
    logs: dict[str, Any] = field(default_factory=dict)
    # [{"traceID": ..., "trace": {...}}] -- Tempo's per-trace response
    # doesn't echo the id back, so the builder attaches it here to keep
    # `tempo:<traceID>` refs resolvable.
    traces: list[dict[str, Any]] = field(default_factory=list)
    # Rows from k8s_resource_events (`k8s_resource_event:<id>`).
    k8s_resource_events: list[dict[str, Any]] = field(default_factory=list)
    topology: dict[str, Any] = field(default_factory=dict)
