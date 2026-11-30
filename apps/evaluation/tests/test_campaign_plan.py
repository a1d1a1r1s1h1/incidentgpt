"""The pre-registered sequence, what is left to run, and the ledger header the campaign is guarded by.

The campaign is only valid if the order was fixed before the first trial and nothing it depends on changes
(docs/experiments/heldout-campaign.md). So: the sequence is a seeded shuffle that anyone can reproduce and whose
digest is recorded; "what is left" is read from the trial files, so an interrupted or excluded trial is simply run
again; and the header in the ledger is machine-readable, so a chunk can refuse to start when the system no longer
matches it.
"""
from __future__ import annotations

import json
import pathlib
import types
from collections import Counter

import pytest
from evaluation.campaign import plan
from evaluation.experiments import catalog

LEDGER = pathlib.Path(__file__).resolve().parents[3] / "docs" / "experiments" / "heldout-ledger.md"


def _fake_sequence():
    cells = {"A": types.SimpleNamespace(experiment_id="exp-a"), "B": types.SimpleNamespace(experiment_id="exp-b")}
    slots = [plan.Slot(1, "A", "exp-a"), plan.Slot(2, "B", "exp-b"), plan.Slot(3, "A", "exp-a")]
    return cells, slots


def _write_trial(directory: pathlib.Path, name: str, experiment_id: str, *, excluded: bool = False) -> None:
    record = {"trial_id": name, "experiment": {"experiment_id": experiment_id}, "excluded": excluded}
    (directory / f"{name}.json").write_text(json.dumps(record), encoding="utf-8")


# --- the sequence -----------------------------------------------------------------------------------------------


def test_the_sequence_has_72_slots_and_each_cell_its_planned_number():
    sequence = plan.build_sequence(seed=1)

    assert [slot.position for slot in sequence] == list(range(1, 73))
    assert Counter(slot.cell for slot in sequence) == Counter(catalog.HELDOUT_SLOTS)
    assert all(catalog.HELDOUT_CELLS[slot.cell].experiment_id == slot.experiment_id for slot in sequence)


def test_the_same_seed_gives_the_same_order_and_another_seed_a_different_one():
    assert plan.build_sequence(seed=7) == plan.build_sequence(seed=7)
    assert plan.build_sequence(seed=7) != plan.build_sequence(seed=8)


def test_the_longest_run_of_one_class_is_counted_by_the_cells_class_letter():
    slots = [plan.Slot(1, "M1", "a"), plan.Slot(2, "M2", "b"), plan.Slot(3, "L1", "c"), plan.Slot(4, "M1", "a")]

    assert plan.longest_class_run(slots) == 2


def test_the_seed_is_chosen_by_a_rule_fixed_in_advance_not_by_taste():
    # The first seed from a stated starting point whose order never runs one class more than four times in a row.
    seed = plan.choose_seed(start=20261130, max_run=4)

    assert plan.longest_class_run(plan.build_sequence(seed)) <= 4
    assert plan.choose_seed(start=20261130, max_run=4) == seed
    assert all(plan.longest_class_run(plan.build_sequence(earlier)) > 4 for earlier in range(20261130, seed))


def test_the_digest_changes_when_the_order_changes():
    sequence = plan.build_sequence(seed=3)
    swapped = [sequence[1], sequence[0], *sequence[2:]]

    assert plan.sequence_digest(sequence) == plan.sequence_digest(list(sequence))
    assert plan.sequence_digest(sequence) != plan.sequence_digest(swapped)


# --- what is left to run ----------------------------------------------------------------------------------------


def test_with_nothing_run_the_next_slots_are_the_first_ones(tmp_path):
    _, sequence = _fake_sequence()

    assert plan.next_slots(sequence, tmp_path, 2) == sequence[:2]


def test_a_good_trial_of_a_cell_uses_up_that_cells_first_slot(tmp_path):
    _, sequence = _fake_sequence()
    _write_trial(tmp_path, "T1", "exp-a")

    assert plan.next_slots(sequence, tmp_path, 2) == [sequence[1], sequence[2]]


def test_an_excluded_trial_does_not_count_so_its_slot_is_run_again(tmp_path):
    _, sequence = _fake_sequence()
    _write_trial(tmp_path, "T1", "exp-a", excluded=True)

    assert plan.next_slots(sequence, tmp_path, 2) == sequence[:2]


def test_nothing_is_left_when_every_slot_has_a_good_trial(tmp_path):
    _, sequence = _fake_sequence()
    for name, experiment in (("T1", "exp-a"), ("T2", "exp-b"), ("T3", "exp-a")):
        _write_trial(tmp_path, name, experiment)

    assert plan.next_slots(sequence, tmp_path, 3) == []


# --- the ledger header ------------------------------------------------------------------------------------------


HEADER_TEXT = """# Ledger

## Header (fixed at pre-registration)

| | |
|---|---|

```json
{"abstain_threshold": 0.35, "correlation_version": "1.2"}
```

## Chunks
"""


def test_the_header_is_the_json_block_under_the_header_heading():
    assert plan.read_header(HEADER_TEXT) == {"abstain_threshold": 0.35, "correlation_version": "1.2"}


def test_a_ledger_with_no_header_block_is_refused():
    with pytest.raises(plan.HeaderError, match="header"):
        plan.read_header("# Ledger\n\nnothing here\n")


def test_a_header_with_blank_values_is_not_filled():
    blank = {key: None for key in plan.HEADER_KEYS}

    assert not plan.header_is_filled(blank)
    assert plan.header_is_filled({key: "x" for key in plan.HEADER_KEYS})


def test_the_mismatch_report_names_every_value_that_differs():
    header = {"abstain_threshold": 0.35, "correlation_version": "1.2", "model": "m"}
    running = {"abstain_threshold": 0.40, "correlation_version": "1.2", "model": "m"}

    assert plan.frozen_mismatches(header, running, keys=("abstain_threshold", "correlation_version", "model")) == [
        "abstain_threshold: the ledger says 0.35, the system is running 0.4"
    ]


def test_a_value_the_system_cannot_report_is_a_mismatch_not_a_pass():
    mismatches = plan.frozen_mismatches({"model": "m"}, {}, keys=("model",))

    assert mismatches and "model" in mismatches[0]


def test_the_sequence_is_rebuilt_from_the_header_and_its_digest_checked():
    sequence = plan.build_sequence(seed=5)
    header = {"sequence": [slot.cell for slot in sequence], "sequence_digest": plan.sequence_digest(sequence)}

    assert plan.sequence_from_header(header) == sequence

    tampered = {**header, "sequence": header["sequence"][::-1]}
    with pytest.raises(plan.HeaderError, match="digest"):
        plan.sequence_from_header(tampered)


def test_the_committed_ledger_has_the_header_block_with_every_key():
    header = plan.read_header(LEDGER.read_text(encoding="utf-8"))

    assert set(header) == set(plan.HEADER_KEYS)
