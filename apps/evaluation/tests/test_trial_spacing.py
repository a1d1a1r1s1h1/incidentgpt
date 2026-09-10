"""Spacing between trials.

A trial's headline features are deltas against the ten minutes before
detection, so the previous trial's fault must be out of that window
before the next one starts. Waiting for the previous *incident* to age
out is not sufficient, and that is the mistake this guards: detected_at
is when the alert fired, while the injection kept running for minutes
afterwards.
"""
import datetime
import json

from evaluation.runner import LOOKBACK_MINUTES, HarnessConfig, LiveHarness


def _harness(tmp_path):
    harness = LiveHarness.__new__(LiveHarness)
    harness.config = HarnessConfig(
        database_url="postgresql://unused",
        core_url="http://unused",
        trials_dir=tmp_path,
    )
    return harness


def _write(tmp_path, trial_id, completed_at):
    payload = {"trial_id": trial_id}
    if completed_at is not None:
        payload["completed_at"] = completed_at.isoformat()
    (tmp_path / f"{trial_id}.json").write_text(json.dumps(payload), encoding="utf-8")


def _ago(minutes):
    return datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=minutes)


def test_the_most_recent_completion_is_found_regardless_of_filename_order(tmp_path):
    """Trial ids stop being ordered by time as soon as --start-index is
    used, so the newest record is found by timestamp, not by name."""
    _write(tmp_path, "TRIAL-0099", _ago(90))
    _write(tmp_path, "TRIAL-0002", _ago(5))

    ended = _harness(tmp_path).last_trial_ended_at()
    assert ended is not None
    assert (datetime.datetime.now(datetime.timezone.utc) - ended).total_seconds() < 400


def test_no_previous_trial_means_nothing_to_wait_for(tmp_path):
    result = _harness(tmp_path).wait_for_previous_telemetry_to_age_out()
    assert result == {"waited_seconds": 0, "previous_trial_ended_at": None}


def test_an_old_enough_trial_does_not_delay_the_next_one(tmp_path):
    _write(tmp_path, "TRIAL-0001", _ago(LOOKBACK_MINUTES + 5))
    result = _harness(tmp_path).wait_for_previous_telemetry_to_age_out()
    assert result["waited_seconds"] == 0
    assert result["previous_trial_ended_at"] is not None


def test_a_recent_trial_is_waited_out(tmp_path, monkeypatch):
    """The regression: two latency trials ran back to back, each
    measuring the tail of the previous injection as its baseline, and
    both reported a negative latency delta while 500ms of delay was
    actively being injected."""
    from evaluation import runner

    slept = []
    monkeypatch.setattr(runner.time, "sleep", slept.append)

    _write(tmp_path, "TRIAL-0001", _ago(2))
    harness = _harness(tmp_path)
    # Bound the wait so a non-advancing clock cannot spin forever; the
    # point of the assertion is that it slept for the remaining window.
    result = harness.wait_for_previous_telemetry_to_age_out(timeout_seconds=0.0001)

    assert slept, "a trial two minutes old must not start immediately"
    assert result["previous_trial_ended_at"] is not None


def test_an_unreadable_trial_record_does_not_break_spacing(tmp_path):
    """A truncated record must not stop the next trial from running --
    but it must not be read as 'nothing ran recently' either, when a
    readable record says otherwise."""
    (tmp_path / "TRIAL-0001.json").write_text("{not json", encoding="utf-8")
    _write(tmp_path, "TRIAL-0002", _ago(LOOKBACK_MINUTES + 1))

    assert _harness(tmp_path).last_trial_ended_at() is not None


def test_a_record_without_a_completion_time_is_skipped(tmp_path):
    _write(tmp_path, "TRIAL-0001", None)
    assert _harness(tmp_path).last_trial_ended_at() is None


# --- host stalls ----------------------------------------------------


def test_a_normal_trial_fits_inside_its_budget():
    from evaluation.experiments import catalog
    from evaluation.runner import trial_budget_seconds

    experiment = catalog.EXPERIMENTS["dependency-outage-inventory"]
    # Detection timeout plus convergence is the whole post-injection
    # path, so the budget must exceed it with margin to spare.
    assert trial_budget_seconds(experiment) > (
        experiment.detection_timeout_seconds + experiment.convergence_seconds
    )


def test_a_suspended_host_is_outside_every_experiments_budget():
    """The real one: the laptop slept seconds after injection and
    Prometheus recorded no scrapes for 27 minutes. No experiment's
    legitimate budget should accommodate that, or the guard would let
    the stall through as a detection failure."""
    from evaluation.experiments import catalog
    from evaluation.runner import trial_budget_seconds

    observed_stall_seconds = 1660
    for experiment_id, experiment in catalog.EXPERIMENTS.items():
        assert trial_budget_seconds(experiment) < observed_stall_seconds, experiment_id
