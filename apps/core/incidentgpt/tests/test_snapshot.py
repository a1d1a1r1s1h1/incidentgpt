import datetime
import json

from incidentgpt.context import enrichment, snapshot
from incidentgpt.context.schemas import RawEvidence

DETECTED_AT = datetime.datetime(2026, 9, 9, 12, 0, 0, tzinfo=datetime.timezone.utc)


def _raw_evidence():
    return RawEvidence(
        metrics={"memory_ratio": {"data": {"result": [{"values": [[1, "0.98"]]}]}}},
        logs={
            "demo": {
                "data": {
                    "result": [
                        {
                            "stream": {"pod": "payment-abc"},
                            "values": [["1788916920000000000", "ERROR boom"]],
                        }
                    ]
                }
            }
        },
        traces=[{"traceID": "abc123", "trace": {"batches": []}}],
        k8s_resource_events=[
            {"id": 1, "timestamp": DETECTED_AT, "resource_kind": "Pod", "reason": "OOMKilled"}
        ],
        topology={"pod": "payment-abc", "deployment": "payment"},
    )


def test_freeze_writes_all_snapshot_files(tmp_path):
    summary = {"oom_killed_count": {"value": 1, "evidence_refs": ["k8s_resource_event:1"]}}
    snapshot_id, digest, directory = snapshot.freeze(
        _raw_evidence(), summary, "0149a4d2-733e-40e4-b54c-4d17f582ea98", tmp_path
    )

    assert snapshot_id == "EVT-0149a4d2-733e-40e4-b54c-4d17f582ea98-v1"
    assert directory.name == snapshot_id
    written = {path.name for path in directory.iterdir()}
    assert written == {
        "metrics.json",
        "logs.jsonl",
        "traces.json",
        "k8s_resource_events.jsonl",
        "evidence_summary.json",
        "topology.json",
    }
    assert len(digest) == 64  # sha256 hex


def test_snapshot_hash_matches_when_recomputed(tmp_path):
    _snapshot_id, digest, directory = snapshot.freeze(_raw_evidence(), {}, "inc-1", tmp_path)
    assert snapshot.compute_directory_hash(directory) == digest


def test_snapshot_hash_changes_if_content_changes(tmp_path):
    _snapshot_id, digest, directory = snapshot.freeze(_raw_evidence(), {}, "inc-1", tmp_path)
    (directory / "topology.json").write_text('{"pod": "tampered"}', encoding="utf-8")
    assert snapshot.compute_directory_hash(directory) != digest


def test_frozen_log_lines_are_flattened_jsonl(tmp_path):
    _snapshot_id, _digest, directory = snapshot.freeze(_raw_evidence(), {}, "inc-1", tmp_path)
    lines = (directory / "logs.jsonl").read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    entry = json.loads(lines[0])
    assert entry["line"] == "ERROR boom"
    assert entry["labels"] == {"pod": "payment-abc"}


def test_datetimes_serialize_as_isoformat(tmp_path):
    _snapshot_id, _digest, directory = snapshot.freeze(_raw_evidence(), {}, "inc-1", tmp_path)
    row = json.loads((directory / "k8s_resource_events.jsonl").read_text(encoding="utf-8").strip())
    assert row["timestamp"] == DETECTED_AT.isoformat()


def test_enrichment_schedule_follows_offsets_then_stops():
    assert enrichment.next_enrichment_time(DETECTED_AT, 1) == DETECTED_AT + datetime.timedelta(seconds=30)
    assert enrichment.next_enrichment_time(DETECTED_AT, 2) == DETECTED_AT + datetime.timedelta(seconds=60)
    assert enrichment.next_enrichment_time(DETECTED_AT, 3) == DETECTED_AT + datetime.timedelta(seconds=120)
    # All scheduled ticks done -- nothing left to schedule.
    assert enrichment.next_enrichment_time(DETECTED_AT, 4) is None
    assert enrichment.next_enrichment_time(DETECTED_AT, 0) is None
