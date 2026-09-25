"""Specifies the replay runner: joins a trial record to its frozen
snapshot, runs a configuration against it, and scores the result
against the same ground truth the live trial recorded.
"""
from __future__ import annotations

import json

import httpx

from evaluation.replay import configurations, runner


def _write_snapshot(tmp_path, snapshot_id, summary):
    directory = tmp_path / snapshot_id
    directory.mkdir()
    (directory / "evidence_summary.json").write_text(json.dumps(summary), encoding="utf-8")
    (directory / "topology.json").write_text(
        json.dumps({"namespace": "demo", "deployment": "payment"}), encoding="utf-8"
    )
    return directory


MEMORY_TRIAL = {
    "trial_id": "TRIAL-0001",
    "ground_truth": {
        "category": "memory_exhaustion",
        "taxonomy_status": "known",
        "acceptable_labels": ["memory_exhaustion"],
    },
    "pipeline": {"configuration": "rules_only", "correlation_version": "1.2"},
    "evidence_snapshot_id": "EVT-0001-v1",
}
MEMORY_SUMMARY = {
    "oom_killed_count": {"value": 5, "evidence_refs": ["k8s_resource_event:1"]},
    "memory_peak_ratio": {"value": 0.98, "evidence_refs": ["prometheus:memory_ratio"]},
}


def test_replaying_rules_only_against_a_real_snapshot_shape_reproduces_the_category(tmp_path):
    _write_snapshot(tmp_path, "EVT-0001-v1", MEMORY_SUMMARY)
    record = runner.replay_trial(MEMORY_TRIAL, tmp_path, configurations.RULES_ONLY)
    assert record["scoring"]["outcome"] == "PASS"
    assert record["correlation_result"]["top_category"] == "memory_exhaustion"
    assert record["excluded"] is False


def test_a_replay_record_names_which_trial_and_snapshot_it_came_from(tmp_path):
    _write_snapshot(tmp_path, "EVT-0001-v1", MEMORY_SUMMARY)
    record = runner.replay_trial(MEMORY_TRIAL, tmp_path, configurations.RULES_ONLY)
    assert record["replay_of"]["trial_id"] == "TRIAL-0001"
    assert record["replay_of"]["evidence_snapshot_id"] == "EVT-0001-v1"
    assert record["trial_id"] == "REPLAY-TRIAL-0001-rules_only"


def test_an_llm_configuration_without_a_provider_is_excluded_not_scored_wrong(tmp_path):
    """Not running is not the same as failing -- an excluded trial
    carries no PASS/FAIL/ABSTAINED verdict at all, so it cannot
    silently drag an accuracy number down."""
    _write_snapshot(tmp_path, "EVT-0001-v1", MEMORY_SUMMARY)
    record = runner.replay_trial(MEMORY_TRIAL, tmp_path, configurations.LLM_ONLY)
    assert record["excluded"] is True
    assert record["excluded_reason"]
    assert record["scoring"] is None


def test_an_abstained_trial_with_no_snapshot_id_raises_a_specific_error(tmp_path):
    """A live trial that abstained never had a prediction_incident, so
    the harness never called the snapshot endpoint for it --
    evidence_snapshot_id is None, not merely a path that failed to
    resolve. This is real recorded data (six trials today), not a
    hypothetical edge case."""
    abstained_trial = {**MEMORY_TRIAL, "evidence_snapshot_id": None}
    try:
        runner.replay_trial(abstained_trial, tmp_path, configurations.RULES_ONLY)
        assert False, "expected FileNotFoundError"
    except FileNotFoundError as error:
        assert "no evidence_snapshot_id" in str(error)


def test_replay_all_excludes_an_abstained_trial_with_no_snapshot_id(tmp_path):
    abstained_trial = {**MEMORY_TRIAL, "trial_id": "TRIAL-0003", "evidence_snapshot_id": None}
    (tmp_path / "trials").mkdir()
    (tmp_path / "trials" / "TRIAL-0003.json").write_text(
        json.dumps(abstained_trial), encoding="utf-8"
    )
    records = runner.replay_all(tmp_path / "trials", tmp_path, configurations.RULES_ONLY)
    assert records[0]["excluded"] is True
    assert "no evidence_snapshot_id" in records[0]["excluded_reason"]


def test_a_missing_local_snapshot_excludes_that_trial_without_aborting_the_run(tmp_path):
    # No snapshot written at all -- replay_all must not raise.
    other_trial = {**MEMORY_TRIAL, "trial_id": "TRIAL-0002", "evidence_snapshot_id": "EVT-missing-v1"}
    (tmp_path / "trials").mkdir()
    for trial in (MEMORY_TRIAL, other_trial):
        (tmp_path / "trials" / f"{trial['trial_id']}.json").write_text(
            json.dumps(trial), encoding="utf-8"
        )
    _write_snapshot(tmp_path, "EVT-0001-v1", MEMORY_SUMMARY)

    records = runner.replay_all(tmp_path / "trials", tmp_path, configurations.RULES_ONLY)

    by_id = {r["replay_of"]["trial_id"]: r for r in records}
    assert by_id["TRIAL-0001"]["excluded"] is False
    assert by_id["TRIAL-0002"]["excluded"] is True
    assert "EVT-missing-v1" in by_id["TRIAL-0002"]["excluded_reason"]


class _TimingOutEngine:
    """A double for a real provider that has gone unreachable mid-run --
    a live model timeout, not a bug in this code."""

    def reason(self, scope, evidence_summary, correlation_result):
        raise httpx.ReadTimeout("timed out")


def test_a_provider_timeout_excludes_that_trial_without_aborting_the_run(tmp_path):
    """A multi-hour replay run against a local model will hit a slow or
    unreachable request eventually. One such trial must not cost every
    other trial's already-computed result, the same posture already
    taken for a missing snapshot."""
    _write_snapshot(tmp_path, "EVT-0001-v1", MEMORY_SUMMARY)
    other_trial = {**MEMORY_TRIAL, "trial_id": "TRIAL-0002"}
    (tmp_path / "trials").mkdir()
    for trial in (MEMORY_TRIAL, other_trial):
        (tmp_path / "trials" / f"{trial['trial_id']}.json").write_text(
            json.dumps(trial), encoding="utf-8"
        )

    records = runner.replay_all(
        tmp_path / "trials",
        tmp_path,
        configurations.LLM_ONLY,
        reasoning_engine=_TimingOutEngine(),
    )

    assert len(records) == 2
    for record in records:
        assert record["excluded"] is True
        assert "timed out" in record["excluded_reason"]
        assert record["scoring"] is None


def test_write_replay_record_round_trips_through_json(tmp_path):
    _write_snapshot(tmp_path, "EVT-0001-v1", MEMORY_SUMMARY)
    record = runner.replay_trial(MEMORY_TRIAL, tmp_path, configurations.RULES_ONLY)
    path = runner.write_replay_record(record, tmp_path / "out")
    assert path.exists()
    assert json.loads(path.read_text(encoding="utf-8"))["trial_id"] == record["trial_id"]
