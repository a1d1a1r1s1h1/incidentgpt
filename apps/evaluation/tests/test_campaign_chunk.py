"""One chunk: a preflight, the next few trials of the pre-registered sequence, and a checkpoint.

The loop is tested with fakes for everything outside it (the harness, the clock, the cluster, the copier), because
what matters here is the discipline: nothing runs on a failed preflight, a stop rule never loses the trials that
already finished, an interrupt still checkpoints, and a snapshot that cannot be copied is written in the ledger instead
of aborting the chunk."""
from __future__ import annotations

import datetime
import json
import pathlib

import pytest
from evaluation.campaign import chunk, plan
from evaluation.campaign.checkpoint import CheckpointError
from evaluation.campaign.preflight import Check
from evaluation.experiments import catalog
from incidentgpt.context.snapshot import compute_directory_hash

FILES = {"metrics.json": "{}", "logs.jsonl": "line\n"}
HEADER = {"correlation_version": "1.2", "abstain_threshold": 0.35, "model": "google/gemini-3.8-flash"}
LEDGER = """# Held-out campaign ledger

## Chunks

| Chunk | Start | End | Trials | Excluded | Host events | Commit |
|---|---|---|---|---|---|---|
| 0 | 2026-11-30 22:12 | 2026-11-30 22:35 | None counted | none | none | x |
"""
T0 = datetime.datetime(2026, 12, 1, 9, 0, tzinfo=datetime.timezone.utc)


class Clock:
    def __init__(self):
        self.current = T0

    def now(self):
        return self.current

    def advance(self, minutes):
        self.current += datetime.timedelta(minutes=minutes)


class FakeProbe:
    def __init__(self):
        self.git_calls: list[list[str]] = []
        self.env = {}

    def kubectl(self, args):
        assert list(args) == ["-n", "incidentgpt", "get", "pods", "-o", "json"]
        pod = {"metadata": {"name": "incidentgpt-core-abc"}, "status": {"phase": "Running"}}
        return json.dumps({"items": [pod]})

    def git(self, args):
        self.git_calls.append(list(args))
        return "abc1234\n" if args[:2] == ["rev-parse", "--short"] else ""

    def commits(self):
        return [call for call in self.git_calls if call[0] == "commit"]


class FakeCopier:
    def __init__(self, fail_for=()):
        self.fail_for = set(fail_for)
        self.calls = []

    def copy(self, pod, snapshot_id, destination):
        self.calls.append(snapshot_id)
        if snapshot_id in self.fail_for:
            return  # reports success and copies nothing, as kubectl cp does for a path that is not there
        destination.mkdir()
        for name, content in FILES.items():
            (destination / name).write_text(content, encoding="utf-8")


def _files_hash(directory: pathlib.Path) -> str:
    reference = directory / "_reference"
    reference.mkdir()
    for name, content in FILES.items():
        (reference / name).write_text(content, encoding="utf-8")
    return compute_directory_hash(reference)


class FakeHarness:
    """Writes the trial file the real harness writes, advancing the clock by what a trial costs."""

    def __init__(self, trials_dir, clock, snapshot_hash, minutes=20, change=None, interrupt_on=None):
        self.trials_dir = trials_dir
        self.clock = clock
        self.snapshot_hash = snapshot_hash
        self.minutes = minutes
        self.change = change or {}
        self.interrupt_on = interrupt_on
        self.calls: list[tuple[str, int]] = []

    def run_suite(self, experiments, start_index=1):
        (experiment,) = experiments
        self.calls.append((experiment.experiment_id, start_index))
        if self.interrupt_on == len(self.calls):
            raise KeyboardInterrupt
        self.clock.advance(self.minutes)
        trial_id = f"TRIAL-{start_index:04d}"
        record = {
            "trial_id": trial_id,
            "started_at": (self.clock.now() - datetime.timedelta(minutes=self.minutes)).isoformat(),
            "completed_at": self.clock.now().isoformat(),
            "experiment": {"experiment_id": experiment.experiment_id},
            "excluded": False,
            "excluded_reason": None,
            "pipeline": {
                "diagnosis_mode": "ai",
                "correlation_version": "1.2",
                "abstain_threshold": 0.35,
                "model": "google/gemini-3.8-flash",
            },
            "evidence_snapshot_id": f"EVT-{start_index}-v1",
            "snapshot_hash": self.snapshot_hash,
            "scoring": {"outcome": "PASS", "predicted_category": "x"},
        }
        record.update(self.change.get(len(self.calls), {}))
        (self.trials_dir / f"{trial_id}.json").write_text(json.dumps(record), encoding="utf-8")
        return [record]


def _slot(position, cell):
    return plan.Slot(position, cell, catalog.HELDOUT_CELLS[cell].experiment_id)


SLOTS = [_slot(1, "M1"), _slot(2, "L1"), _slot(3, "C1")]


class World:
    """The directories, fakes and services one chunk needs."""

    def __init__(self, tmp_path, **harness_options):
        self.tmp = tmp_path
        self.trials = tmp_path / "heldout_trials"
        self.trials.mkdir()
        self.snapshots = tmp_path / "snapshots"
        self.backups = tmp_path / "backups"
        self.ledger = tmp_path / "ledger.md"
        self.ledger.write_text(LEDGER, encoding="utf-8")
        self.clock = Clock()
        self.probe = FakeProbe()
        self.copier = FakeCopier()
        self.harness = FakeHarness(self.trials, self.clock, _files_hash(tmp_path), **harness_options)
        self.trial_check_slots = []
        self.chunk_checks = [("quiet", lambda probe: Check("quiet", True, ""))]
        self.trial_check = lambda slot: Check("still quiet", True, "")

    def config(self, **changes):
        values = {
            "label": "1",
            "counted": True,
            "max_trials": 3,
            "budget": datetime.timedelta(minutes=60),
            "trial_estimate": datetime.timedelta(minutes=20),
            "trials_dir": self.trials,
            "snapshots_dir": self.snapshots,
            "backup_dir": self.backups,
            "ledger_path": self.ledger,
            "first_trial_number": 5001,
        }
        values.update(changes)
        return chunk.ChunkConfig(**values)

    def services(self):
        def trial_checks(slot):
            self.trial_check_slots.append(slot.cell)
            return [("still quiet", self.trial_check)] if self.trial_check else []

        return chunk.Services(
            probe=self.probe,
            harness=self.harness,
            copier=self.copier,
            now=self.clock.now,
            chunk_checks=self.chunk_checks,
            trial_checks=trial_checks,
        )

    def run(self, slots=SLOTS, header=HEADER, **config_changes):
        return chunk.run_chunk(self.config(**config_changes), slots, header, self.services())

    def ledger_text(self):
        return self.ledger.read_text(encoding="utf-8")


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


# --- numbering --------------------------------------------------------------------------------------------------


def test_the_first_trial_number_is_the_configured_start_when_the_folder_is_empty(tmp_path):
    assert chunk.next_trial_number(tmp_path, 5001) == 5001


def test_numbers_continue_after_the_highest_recorded_one_so_nothing_is_overwritten(tmp_path):
    for name in ("TRIAL-5001", "TRIAL-5004", "notes"):
        (tmp_path / f"{name}.json").write_text("{}", encoding="utf-8")

    assert chunk.next_trial_number(tmp_path, 5001) == 5005


def test_a_folder_holding_only_lower_numbers_still_starts_at_the_configured_one(tmp_path):
    (tmp_path / "TRIAL-0042.json").write_text("{}", encoding="utf-8")

    assert chunk.next_trial_number(tmp_path, 5001) == 5001


# --- the preflight gate -----------------------------------------------------------------------------------------


def test_a_failed_preflight_runs_nothing_writes_no_row_and_makes_no_commit(world):
    world.chunk_checks = [("Tempo answers", lambda probe: Check("Tempo answers", False, "Tempo says 'not ready'"))]

    result = world.run()

    assert result.status == "preflight failed"
    assert "Tempo answers" in result.stop_reason and "not ready" in result.stop_reason
    assert world.harness.calls == []
    assert world.ledger_text() == LEDGER
    assert world.probe.commits() == []
    assert not result.ok


def test_every_failing_check_is_named_not_just_the_first(world):
    world.chunk_checks = [
        ("a", lambda probe: Check("a", False, "first problem")),
        ("b", lambda probe: Check("b", False, "second problem")),
    ]

    result = world.run()

    assert "first problem" in result.stop_reason and "second problem" in result.stop_reason


# --- running the slots ------------------------------------------------------------------------------------------


def test_the_slots_are_run_in_order_with_consecutive_trial_numbers(world):
    result = world.run()

    assert world.harness.calls == [(slot.experiment_id, 5001 + index) for index, slot in enumerate(SLOTS)]
    assert result.status == "complete" and result.ok
    assert [item.trial_id for item in result.summaries] == ["TRIAL-5001", "TRIAL-5002", "TRIAL-5003"]


def test_numbers_continue_after_trials_already_on_disk(world):
    (world.trials / "TRIAL-5001.json").write_text("{}", encoding="utf-8")
    (world.trials / "TRIAL-5002.json").write_text("{}", encoding="utf-8")

    world.run(slots=SLOTS[:1])

    assert world.harness.calls[0][1] == 5003


def test_no_more_than_the_configured_number_of_trials_run(world):
    result = world.run(max_trials=2)

    assert len(world.harness.calls) == 2
    assert result.status == "complete"


def test_no_new_trial_starts_when_it_would_not_fit_in_the_budget(world):
    result = world.run(budget=datetime.timedelta(minutes=50))

    # 0 min: the first always starts. 20 min: 20 + 20 fits in 50. 40 min: 40 + 20 does not.
    assert len(world.harness.calls) == 2
    assert result.status == "stopped" and "time budget" in result.stop_reason


def test_the_checks_between_trials_are_asked_for_each_next_slot_but_not_before_the_first(world):
    world.run()

    assert world.trial_check_slots == ["L1", "C1"]


def test_a_between_trial_check_that_fails_stops_the_chunk_and_says_so_in_the_row(world):
    world.trial_check = lambda slot: Check("still quiet", False, "DemoHighRequestLatency (checkout) is firing")

    result = world.run()

    assert len(world.harness.calls) == 1
    assert result.status == "stopped"
    assert "DemoHighRequestLatency" in result.stop_reason
    assert "DemoHighRequestLatency" in world.ledger_text()


# --- stop rules never lose finished work ------------------------------------------------------------------------


def test_an_excluded_trial_stops_the_chunk_but_the_finished_ones_are_still_saved(tmp_path):
    world = World(tmp_path, change={2: {"excluded": True, "excluded_reason": "the host slept"}})

    result = world.run()

    assert len(world.harness.calls) == 2
    assert result.status == "stopped" and "TRIAL-5002" in result.stop_reason and "the host slept" in result.stop_reason
    row = world.ledger_text().splitlines()[-1]
    assert "TRIAL-5001: M1, PASS" in row and "TRIAL-5002: the host slept" in row


def test_a_counted_trial_recorded_under_other_frozen_values_stops_the_chunk_and_is_flagged(tmp_path):
    other = {"pipeline": {"diagnosis_mode": "ai", "correlation_version": "1.2", "abstain_threshold": 0.4, "model": "google/gemini-3.8-flash"}}
    world = World(tmp_path, change={1: other})

    result = world.run()

    assert len(world.harness.calls) == 1
    assert result.status == "stopped" and "abstain_threshold" in result.stop_reason
    assert "PROBLEM" in world.ledger_text()


def test_a_trial_the_harness_left_no_record_for_stops_the_chunk_instead_of_crashing(world):
    world.harness.run_suite = lambda experiments, start_index=1: []

    result = world.run()

    assert result.status == "stopped" and "TRIAL-5001" in result.stop_reason
    assert world.probe.commits() == []  # nothing to save


def test_an_interrupt_still_saves_what_finished(tmp_path):
    world = World(tmp_path, interrupt_on=2)

    result = world.run()

    assert result.status == "interrupted"
    assert [item.trial_id for item in result.summaries] == ["TRIAL-5001"]
    assert "TRIAL-5001: M1, PASS" in world.ledger_text()
    assert "interrupted" in world.ledger_text()


# --- a pilot ----------------------------------------------------------------------------------------------------


def test_a_pilot_is_recorded_but_not_held_to_the_frozen_values(tmp_path):
    other = {"pipeline": {"diagnosis_mode": "rules", "correlation_version": "9", "abstain_threshold": 0.9, "model": "m"}}
    world = World(tmp_path, change={1: other})

    result = world.run(slots=SLOTS[:1], label="P1", counted=False, header={})

    assert result.status == "complete"
    assert world.ledger_text().splitlines()[-1].startswith("| P1 |")


# --- nothing to run ---------------------------------------------------------------------------------------------


def test_no_slots_left_is_not_a_chunk_so_no_row_and_no_commit(world):
    result = world.run(slots=[])

    assert result.status == "no trials ran"
    assert world.ledger_text() == LEDGER
    assert world.probe.commits() == []


# --- the checkpoint ---------------------------------------------------------------------------------------------


def test_snapshots_are_copied_zipped_and_the_zip_read_back_before_the_row_is_written(world):
    result = world.run(slots=SLOTS[:2])

    assert sorted(path.name for path in world.snapshots.iterdir()) == ["EVT-5001-v1", "EVT-5002-v1"]
    assert result.backup is not None and result.backup.path.exists()
    assert result.backup.entries == 2 + 2 * len(FILES)
    assert all(item.ok for item in result.copies)


def test_a_snapshot_that_cannot_be_copied_is_written_in_the_ledger_and_the_chunk_is_not_ok(world):
    world.copier = FakeCopier(fail_for={"EVT-5002-v1"})

    result = world.run(slots=SLOTS[:2])

    assert not result.ok
    row = world.ledger_text().splitlines()[-1]
    assert "snapshot copy failed for TRIAL-5002" in row
    assert len(world.probe.commits()) == 1  # the other trial's work is still saved


def test_the_row_records_the_code_the_chunk_ran_on_and_that_was_asked_before_the_commit(world):
    world.run(slots=SLOTS[:1])

    assert world.ledger_text().splitlines()[-1].rstrip().endswith("| code abc1234 |")
    kinds = [call[0] for call in world.probe.git_calls]
    assert kinds.index("rev-parse") < kinds.index("commit")


def test_the_trials_and_the_ledger_are_committed_together_and_nothing_else(world):
    world.run(slots=SLOTS[:1])

    add = next(call for call in world.probe.git_calls if call[0] == "add")
    assert add == ["add", "--", str(world.trials), str(world.ledger)]
    (commit,) = world.probe.commits()
    assert commit[:2] == ["commit", "-m"]
    assert "chunk 1" in commit[2] and "TRIAL-5001" in commit[2]


def test_a_commit_trailer_is_added_when_one_is_given(world):
    world.run(slots=SLOTS[:1], commit_trailer="Co-Authored-By: Someone <someone@example.com>")

    assert world.probe.commits()[0][2].rstrip().endswith("Co-Authored-By: Someone <someone@example.com>")


def test_a_chunk_label_that_already_has_a_row_is_refused_before_any_trial_runs(world):
    with pytest.raises(CheckpointError, match="already has a row"):
        world.run(slots=SLOTS[:1], label="0")

    assert world.harness.calls == []  # not after an hour of trials
    assert world.probe.commits() == []


# --- trials waiting for a checkpoint ----------------------------------------------------------------------------


def test_a_trial_file_not_mentioned_in_the_ledger_is_waiting_for_a_checkpoint(tmp_path):
    trials = tmp_path / "trials"
    trials.mkdir()
    for name in ("TRIAL-5001", "TRIAL-5002"):
        (trials / f"{name}.json").write_text("{}", encoding="utf-8")
    ledger = tmp_path / "ledger.md"
    ledger.write_text(LEDGER + "| 1 | a | b | TRIAL-5001: M1, PASS | none | none | code x |\n", encoding="utf-8")

    assert chunk.uncheckpointed_trials(trials, ledger) == ["TRIAL-5002"]


def test_the_check_names_them_and_says_what_to_do(tmp_path):
    trials = tmp_path / "trials"
    trials.mkdir()
    (trials / "TRIAL-5002.json").write_text("{}", encoding="utf-8")
    ledger = tmp_path / "ledger.md"
    ledger.write_text(LEDGER, encoding="utf-8")

    check = chunk.no_uncheckpointed_trials(trials, ledger)

    assert not check.ok and "TRIAL-5002" in check.detail and "checkpoint" in check.detail


def test_with_every_trial_in_the_ledger_the_check_passes(tmp_path):
    trials = tmp_path / "trials"
    trials.mkdir()
    ledger = tmp_path / "ledger.md"
    ledger.write_text(LEDGER, encoding="utf-8")

    assert chunk.no_uncheckpointed_trials(trials, ledger).ok


# --- recovering an interrupted chunk ----------------------------------------------------------------------------


def test_a_checkpoint_can_be_made_afterwards_from_the_trial_files_alone(tmp_path):
    first = World(tmp_path)
    first.run(slots=SLOTS[:2], max_trials=2)
    # Undo the checkpoint, as if the process had died after the trials but before it: row and commit gone.
    first.ledger.write_text(LEDGER, encoding="utf-8")
    first.probe.git_calls.clear()

    outcome = chunk.checkpoint_trials(first.config(label="2"), HEADER, ["TRIAL-5001", "TRIAL-5002"], first.services())

    assert [item.trial_id for item in outcome.summaries] == ["TRIAL-5001", "TRIAL-5002"]
    row = first.ledger_text().splitlines()[-1]
    assert row.startswith("| 2 |") and "TRIAL-5002: L1, PASS" in row
    assert "2026-12-01 09:00" in row and "2026-12-01 09:40" in row  # the window comes from the records themselves
    assert len(first.probe.commits()) == 1
