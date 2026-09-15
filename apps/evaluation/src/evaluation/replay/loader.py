"""Reads a frozen Evidence Snapshot back off disk.

Deliberately thin: `evidence_summary.json` and `topology.json` are
already exactly the shapes the live pipeline computes them as
(evidence_summary, scope), so this does no re-derivation -- it is the
same contract replay depends on for validity in the first place. The
raw per-source files (metrics/logs/traces/k8s_resource_events) are not
loaded by default; nothing in the pipeline configurations replay runs
today needs them, since correlation and reasoning both operate on the
already-extracted evidence_summary, not raw payloads.
"""
from __future__ import annotations

import json
import pathlib
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class LoadedSnapshot:
    snapshot_id: str
    scope: dict[str, Any]
    evidence_summary: dict[str, Any]
    directory: pathlib.Path


def snapshot_path(snapshots_dir: pathlib.Path, evidence_snapshot_id: str) -> pathlib.Path:
    return pathlib.Path(snapshots_dir) / evidence_snapshot_id


def load_snapshot(directory: pathlib.Path) -> LoadedSnapshot:
    """Raises FileNotFoundError with the directory named in it if the
    snapshot is missing -- a replay run reads dozens of these in a
    loop, and "which one" matters more here than in most places."""
    directory = pathlib.Path(directory)
    summary_path = directory / "evidence_summary.json"
    topology_path = directory / "topology.json"
    if not summary_path.exists():
        raise FileNotFoundError(f"no evidence_summary.json in {directory}")

    evidence_summary = json.loads(summary_path.read_text(encoding="utf-8"))
    scope = (
        json.loads(topology_path.read_text(encoding="utf-8")) if topology_path.exists() else {}
    )
    return LoadedSnapshot(
        snapshot_id=directory.name,
        scope=scope,
        evidence_summary=evidence_summary,
        directory=directory,
    )
