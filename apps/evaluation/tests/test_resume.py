"""Resuming an interrupted suite.

A suite runs for hours and the machine running it will not reliably
stay awake for all of them. The unit of loss on an interruption should
be one trial, not the whole run, so re-issuing the same command has to
pick up the shortfall rather than start over or duplicate.
"""
import json

from evaluation.cli import next_trial_index, pending_experiments


def _write(tmp_path, trial_id, experiment_id, version="1.2", excluded=False):
    (tmp_path / f"{trial_id}.json").write_text(
        json.dumps(
            {
                "trial_id": trial_id,
                "experiment": {"experiment_id": experiment_id},
                "excluded": excluded,
                "pipeline": {"correlation_version": version},
            }
        ),
        encoding="utf-8",
    )


def test_only_the_shortfall_is_queued(tmp_path):
    _write(tmp_path, "TRIAL-0001", "memory-exhaustion-80MB")
    _write(tmp_path, "TRIAL-0002", "memory-exhaustion-80MB")

    pending, version, counts = pending_experiments(
        ["memory-exhaustion-80MB", "network-latency-500ms"], tmp_path, target=3
    )
    assert version == "1.2"
    assert counts == {"memory-exhaustion-80MB": 2, "network-latency-500ms": 0}
    assert pending == [
        "memory-exhaustion-80MB",
        "network-latency-500ms",
        "network-latency-500ms",
        "network-latency-500ms",
    ]


def test_nothing_is_queued_once_the_target_is_met(tmp_path):
    _write(tmp_path, "TRIAL-0001", "memory-exhaustion-80MB")
    pending, _version, _counts = pending_experiments(
        ["memory-exhaustion-80MB"], tmp_path, target=1
    )
    assert pending == []


def test_an_excluded_trial_does_not_discharge_the_obligation(tmp_path):
    """A trial thrown out for a contaminated window, or for a fault that
    never injected, has not measured anything."""
    _write(tmp_path, "TRIAL-0001", "memory-exhaustion-80MB", excluded=True)
    pending, _version, counts = pending_experiments(
        ["memory-exhaustion-80MB"], tmp_path, target=1
    )
    assert counts["memory-exhaustion-80MB"] == 0
    assert pending == ["memory-exhaustion-80MB"]


def test_trials_from_an_older_pipeline_version_do_not_count(tmp_path):
    _write(tmp_path, "TRIAL-0001", "memory-exhaustion-80MB", version="1.1")
    _write(tmp_path, "TRIAL-0002", "network-latency-500ms", version="1.2")

    pending, version, counts = pending_experiments(
        ["memory-exhaustion-80MB"], tmp_path, target=1
    )
    assert version == "1.2"
    assert counts["memory-exhaustion-80MB"] == 0
    assert pending == ["memory-exhaustion-80MB"]


def test_an_unreadable_record_does_not_stop_the_resume(tmp_path):
    (tmp_path / "TRIAL-0001.json").write_text("{truncated", encoding="utf-8")
    _write(tmp_path, "TRIAL-0002", "memory-exhaustion-80MB")

    pending, _version, counts = pending_experiments(
        ["memory-exhaustion-80MB"], tmp_path, target=1
    )
    assert counts["memory-exhaustion-80MB"] == 1
    assert pending == []


# --- trial numbering ------------------------------------------------


def test_the_next_index_never_overwrites_an_existing_record(tmp_path):
    """Trial ids name the file a record is written to, so a fixed
    default would destroy existing results the moment a run resumed."""
    _write(tmp_path, "TRIAL-0001", "memory-exhaustion-80MB")
    _write(tmp_path, "TRIAL-0042", "network-latency-500ms")
    assert next_trial_index(tmp_path) == 43


def test_an_empty_trials_directory_starts_at_one(tmp_path):
    assert next_trial_index(tmp_path) == 1


def test_a_stray_filename_does_not_break_numbering(tmp_path):
    _write(tmp_path, "TRIAL-0007", "memory-exhaustion-80MB")
    (tmp_path / "TRIAL-notanumber.json").write_text("{}", encoding="utf-8")
    assert next_trial_index(tmp_path) == 8
