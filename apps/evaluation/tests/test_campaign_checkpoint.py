"""What a chunk saves when it ends: a check that each trial was recorded under the frozen values, one ledger row per
chunk that is never edited afterwards, and a verified zip of the trials and their evidence snapshots.

A trial recorded under a different threshold, correlation version or model than the pre-registered one is not a
held-out result, so the checkpoint names it instead of letting it slide into the counts."""
from __future__ import annotations

import datetime
import json
import re
import zipfile

import pytest
from evaluation.campaign import checkpoint
from evaluation.campaign.checkpoint import CheckpointError
from evaluation.experiments import catalog

HEADER = {
    "correlation_version": "1.2",
    "abstain_threshold": 0.35,
    "model": "google/gemini-3.8-flash",
}
M1 = catalog.HELDOUT_CELLS["M1"].experiment_id


def _record(trial_id="TRIAL-5001", experiment_id=M1, **changes):
    record = {
        "trial_id": trial_id,
        "experiment": {"experiment_id": experiment_id},
        "excluded": False,
        "excluded_reason": None,
        "pipeline": {
            "diagnosis_mode": "ai",
            "diagnosis_source": "ai",
            "correlation_version": "1.2",
            "abstain_threshold": 0.35,
            "model": "google/gemini-3.8-flash",
        },
        "evidence_snapshot_id": "EVT-1-v1",
        "snapshot_hash": "abc",
        "scoring": {"outcome": "PASS", "predicted_category": "memory_exhaustion"},
    }
    record.update(changes)
    return record


def _cells(row):
    return [part.strip() for part in re.split(r"(?<!\\)\|", row)[1:-1]]


# --- naming the cell --------------------------------------------------------------------------------------------


def test_a_held_out_experiment_is_named_by_its_cell_and_an_unknown_one_by_a_question_mark():
    assert checkpoint.cell_of(M1) == "M1"
    assert checkpoint.cell_of("not-an-experiment") == "?"


# --- checking a record against the header -----------------------------------------------------------------------


def test_a_record_made_under_the_frozen_values_has_no_problems():
    assert checkpoint.check_record(_record(), "TRIAL-5001", HEADER, counted=True) == []


def test_a_file_whose_trial_id_disagrees_with_its_name_is_reported():
    problems = checkpoint.check_record(_record(trial_id="TRIAL-5002"), "TRIAL-5001", HEADER, counted=True)

    assert any("TRIAL-5002" in problem and "TRIAL-5001" in problem for problem in problems)


def test_an_exclusion_without_a_reason_is_reported():
    problems = checkpoint.check_record(_record(excluded=True), "TRIAL-5001", HEADER, counted=True)

    assert any("reason" in problem for problem in problems)


@pytest.mark.parametrize(
    ("field", "value", "word"),
    [
        ("abstain_threshold", 0.4, "abstain_threshold"),
        ("correlation_version", "1.3", "correlation_version"),
        ("model", "some/other-model", "model"),
        ("diagnosis_mode", "rules", "diagnosis_mode"),
    ],
)
def test_a_counted_trial_recorded_under_other_values_is_reported_by_name(field, value, word):
    record = _record()
    record["pipeline"][field] = value

    problems = checkpoint.check_record(record, "TRIAL-5001", HEADER, counted=True)

    assert any(word in problem for problem in problems)


def test_a_pilot_is_not_held_to_the_frozen_values():
    record = _record()
    record["pipeline"]["abstain_threshold"] = 0.9

    assert checkpoint.check_record(record, "TRIAL-5001", {}, counted=False) == []


def test_an_excluded_trial_is_not_held_to_the_frozen_values_because_it_does_not_count():
    record = _record(excluded=True, excluded_reason="the host slept")
    record["pipeline"]["abstain_threshold"] = 0.9

    assert checkpoint.check_record(record, "TRIAL-5001", HEADER, counted=True) == []


def test_a_snapshot_id_with_no_hash_is_reported_because_it_could_not_be_verified():
    problems = checkpoint.check_record(_record(snapshot_hash=None), "TRIAL-5001", HEADER, counted=True)

    assert any("hash" in problem for problem in problems)


# --- summarising ------------------------------------------------------------------------------------------------


def test_a_summary_carries_the_cell_the_outcome_and_the_prediction():
    summary = checkpoint.summarize(_record(), problems=[])

    assert (summary.trial_id, summary.cell, summary.outcome, summary.predicted) == (
        "TRIAL-5001",
        "M1",
        "PASS",
        "memory_exhaustion",
    )
    assert not summary.excluded


def test_an_excluded_summary_keeps_its_reason():
    summary = checkpoint.summarize(_record(excluded=True, excluded_reason="the host slept"), problems=[])

    assert summary.excluded and summary.excluded_reason == "the host slept"


# --- the ledger row ---------------------------------------------------------------------------------------------

START = datetime.datetime(2026, 12, 1, 9, 5, tzinfo=datetime.timezone.utc)
END = datetime.datetime(2026, 12, 1, 10, 2, tzinfo=datetime.timezone.utc)


def test_the_row_lists_trials_by_cell_and_outcome_and_exclusions_by_reason():
    good = checkpoint.summarize(_record("TRIAL-5001"), problems=[])
    bad = checkpoint.summarize(
        _record("TRIAL-5002", excluded=True, excluded_reason="the host slept"), problems=[]
    )

    row = checkpoint.ledger_row("3", START, END, [good, bad], "none", "abc1234")

    cells = _cells(row)
    assert len(cells) == 7
    assert cells[0] == "3"
    assert cells[1] == "2026-12-01 09:05" and cells[2] == "2026-12-01 10:02"
    assert "TRIAL-5001: M1, PASS" in cells[3]
    assert "TRIAL-5002" not in cells[3]
    assert cells[4] == "TRIAL-5002: the host slept"
    assert cells[5] == "none"
    assert cells[6] == "code abc1234"


def test_a_pipe_or_newline_in_a_reason_cannot_break_the_table():
    bad = checkpoint.summarize(
        _record(excluded=True, excluded_reason="a | b\nsecond line"), problems=[]
    )

    row = checkpoint.ledger_row("3", START, END, [bad], "none", "abc1234")

    assert "\n" not in row
    assert len(_cells(row)) == 7


def test_a_chunk_that_ran_nothing_says_so():
    row = checkpoint.ledger_row("3", START, END, [], "preflight failed", "abc1234")

    cells = _cells(row)
    assert cells[3] == "none" and cells[4] == "none"


def test_problems_found_in_a_record_are_written_in_the_row_not_hidden():
    flagged = checkpoint.summarize(_record(), problems=["abstain_threshold: ledger says 0.35, record says 0.4"])

    row = checkpoint.ledger_row("3", START, END, [flagged], "none", "abc1234")

    assert "abstain_threshold" in row


LEDGER = """# Held-out campaign ledger

## Chunks

| Chunk | Start | End | Trials | Excluded | Host events | Commit |
|---|---|---|---|---|---|---|
| 0 | 2026-11-30 22:12 | 2026-11-30 22:35 | None counted | none | none | x |
"""


def test_a_row_is_appended_after_the_last_row_and_nothing_before_it_changes(tmp_path):
    ledger = tmp_path / "ledger.md"
    ledger.write_text(LEDGER, encoding="utf-8")
    row = checkpoint.ledger_row("1", START, END, [], "none", "abc1234")

    checkpoint.append_ledger_row(ledger, row)

    assert ledger.read_text(encoding="utf-8") == LEDGER + row + "\n"


def test_a_ledger_with_no_final_newline_still_gets_the_row_on_its_own_line(tmp_path):
    ledger = tmp_path / "ledger.md"
    ledger.write_text(LEDGER.rstrip("\n"), encoding="utf-8")

    checkpoint.append_ledger_row(ledger, checkpoint.ledger_row("1", START, END, [], "none", "abc"))

    assert ledger.read_text(encoding="utf-8").splitlines()[-1].startswith("| 1 |")


def test_a_chunk_that_already_has_a_row_is_refused_because_rows_are_never_edited(tmp_path):
    ledger = tmp_path / "ledger.md"
    ledger.write_text(LEDGER, encoding="utf-8")

    with pytest.raises(CheckpointError, match="already has a row"):
        checkpoint.append_ledger_row(ledger, checkpoint.ledger_row("0", START, END, [], "none", "abc"))

    assert ledger.read_text(encoding="utf-8") == LEDGER


def test_a_ledger_that_does_not_end_with_the_chunk_table_is_refused(tmp_path):
    ledger = tmp_path / "ledger.md"
    ledger.write_text("# Ledger\n\nno table here\n", encoding="utf-8")

    with pytest.raises(CheckpointError, match="table"):
        checkpoint.append_ledger_row(ledger, checkpoint.ledger_row("1", START, END, [], "none", "abc"))


# --- loading ----------------------------------------------------------------------------------------------------


def test_a_trial_file_that_is_not_valid_json_is_a_checkpoint_error_naming_it(tmp_path):
    path = tmp_path / "TRIAL-5001.json"
    path.write_text("{not json", encoding="utf-8")

    with pytest.raises(CheckpointError, match="TRIAL-5001"):
        checkpoint.load_trial(path)


def test_a_trial_file_loads_to_its_record(tmp_path):
    path = tmp_path / "TRIAL-5001.json"
    path.write_text(json.dumps(_record()), encoding="utf-8")

    assert checkpoint.load_trial(path)["trial_id"] == "TRIAL-5001"


# --- the backup zip ---------------------------------------------------------------------------------------------


def _snapshot(directory, name="EVT-1-v1"):
    folder = directory / name
    folder.mkdir(parents=True)
    (folder / "metrics.json").write_text("{}", encoding="utf-8")
    (folder / "logs.jsonl").write_text("", encoding="utf-8")
    return folder


def test_the_backup_holds_each_trial_file_and_every_file_of_each_snapshot(tmp_path):
    trial = tmp_path / "TRIAL-5001.json"
    trial.write_text(json.dumps(_record()), encoding="utf-8")
    snapshot = _snapshot(tmp_path / "snapshots")

    backup = checkpoint.make_backup(tmp_path / "out" / "chunk-1.zip", [trial], [snapshot])

    with zipfile.ZipFile(backup.path) as archive:
        assert sorted(archive.namelist()) == [
            "snapshots/EVT-1-v1/logs.jsonl",
            "snapshots/EVT-1-v1/metrics.json",
            "trials/TRIAL-5001.json",
        ]
    assert backup.entries == 3 and backup.bytes > 0


def test_an_archive_that_lacks_an_expected_entry_fails_verification(tmp_path):
    archive_path = tmp_path / "x.zip"
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("trials/TRIAL-5001.json", "{}")

    with pytest.raises(CheckpointError, match="snapshots/EVT-1-v1/metrics.json"):
        checkpoint.verify_backup(archive_path, ["trials/TRIAL-5001.json", "snapshots/EVT-1-v1/metrics.json"])


def test_a_corrupt_archive_fails_verification(tmp_path):
    archive_path = tmp_path / "x.zip"
    archive_path.write_bytes(b"this is not a zip file")

    with pytest.raises(CheckpointError, match="zip"):
        checkpoint.verify_backup(archive_path, ["trials/TRIAL-5001.json"])
