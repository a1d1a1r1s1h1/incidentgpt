"""Immutable Evidence Snapshot.

Freezes an incident's raw evidence to disk with a content hash. This
exists because the live stores (Prometheus/Loki/Tempo) have finite
retention, so re-querying them later would not reliably reproduce what
IncidentGPT actually saw -- offline replay and the ablation
comparisons need every pipeline configuration to see exactly the same
frozen input.

File layout matches the design spec, one file per source. There is no
separate deployment-history file: deployment and ReplicaSet changes
are rows in k8s_resource_events like everything else.
"""
from __future__ import annotations

import datetime
import hashlib
import json
import pathlib
import uuid
from typing import Any

from incidentgpt.context.schemas import RawEvidence

SNAPSHOT_VERSION = 1


def snapshot_id_for(incident_id: Any, version: int = SNAPSHOT_VERSION) -> str:
    return f"EVT-{incident_id}-v{version}"


def _json_default(value: Any) -> Any:
    if isinstance(value, (datetime.datetime, datetime.date)):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    return str(value)


def _write_json(path: pathlib.Path, payload: Any) -> None:
    path.write_text(
        json.dumps(payload, indent=2, sort_keys=True, default=_json_default), encoding="utf-8"
    )


def _write_jsonl(path: pathlib.Path, rows: list[dict[str, Any]]) -> None:
    lines = [json.dumps(row, sort_keys=True, default=_json_default) for row in rows]
    path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")


def _flatten_log_lines(logs: dict[str, Any]) -> list[dict[str, Any]]:
    flattened: list[dict[str, Any]] = []
    for query_name, result in logs.items():
        for stream in (result or {}).get("data", {}).get("result", []):
            labels = stream.get("stream", {})
            for entry in stream.get("values", []):
                if len(entry) < 2:
                    continue
                flattened.append(
                    {
                        "query": query_name,
                        "labels": labels,
                        "timestamp_ns": entry[0],
                        "line": entry[1],
                    }
                )
    return flattened


def compute_directory_hash(directory: pathlib.Path) -> str:
    """sha256 over each file's name and bytes in sorted order, so the
    hash covers the whole frozen set and is reproducible."""
    digest = hashlib.sha256()
    for path in sorted(p for p in directory.iterdir() if p.is_file()):
        digest.update(path.name.encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
    return digest.hexdigest()


def freeze(
    raw: RawEvidence,
    evidence_summary: dict[str, Any],
    incident_id: Any,
    output_root: pathlib.Path | str,
    version: int = SNAPSHOT_VERSION,
) -> tuple[str, str, pathlib.Path]:
    """Writes the snapshot and returns (snapshot_id, sha256, path)."""
    snapshot_id = snapshot_id_for(incident_id, version)
    directory = pathlib.Path(output_root) / snapshot_id
    directory.mkdir(parents=True, exist_ok=True)

    _write_json(directory / "metrics.json", raw.metrics)
    _write_jsonl(directory / "logs.jsonl", _flatten_log_lines(raw.logs))
    _write_json(directory / "traces.json", raw.traces)
    _write_jsonl(directory / "k8s_resource_events.jsonl", raw.k8s_resource_events)
    _write_json(directory / "evidence_summary.json", evidence_summary)
    _write_json(directory / "topology.json", raw.topology)

    return snapshot_id, compute_directory_hash(directory), directory
