"""Specifies the replay snapshot loader: reads evidence_summary.json
and topology.json back exactly as the live pipeline wrote them.
"""
from __future__ import annotations

import json

from evaluation.replay import loader


def _write_snapshot(tmp_path, name="EVT-abc-v1", summary=None, topology=None):
    directory = tmp_path / name
    directory.mkdir()
    (directory / "evidence_summary.json").write_text(
        json.dumps(summary if summary is not None else {"oom_killed_count": {"value": 1}}),
        encoding="utf-8",
    )
    if topology is not None:
        (directory / "topology.json").write_text(json.dumps(topology), encoding="utf-8")
    return directory


def test_loads_the_evidence_summary_and_scope(tmp_path):
    directory = _write_snapshot(
        tmp_path,
        summary={"oom_killed_count": {"value": 3, "evidence_refs": []}},
        topology={"namespace": "demo", "deployment": "payment"},
    )
    snapshot = loader.load_snapshot(directory)
    assert snapshot.evidence_summary == {"oom_killed_count": {"value": 3, "evidence_refs": []}}
    assert snapshot.scope == {"namespace": "demo", "deployment": "payment"}
    assert snapshot.snapshot_id == "EVT-abc-v1"


def test_a_missing_topology_file_yields_an_empty_scope_not_an_error(tmp_path):
    directory = _write_snapshot(tmp_path, topology=None)
    snapshot = loader.load_snapshot(directory)
    assert snapshot.scope == {}


def test_a_missing_snapshot_directory_raises_naming_the_path(tmp_path):
    missing = tmp_path / "EVT-does-not-exist-v1"
    try:
        loader.load_snapshot(missing)
        assert False, "expected FileNotFoundError"
    except FileNotFoundError as error:
        assert "EVT-does-not-exist-v1" in str(error)


def test_snapshot_path_joins_the_directory_and_id(tmp_path):
    assert loader.snapshot_path(tmp_path, "EVT-x-v1") == tmp_path / "EVT-x-v1"
