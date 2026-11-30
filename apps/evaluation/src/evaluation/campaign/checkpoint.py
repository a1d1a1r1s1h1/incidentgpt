"""What a chunk saves when it ends.

A checkpoint checks that each trial it produced was recorded under the pre-registered values (a trial run under a
different threshold, correlation version or model is not a held-out result and must be named, not counted), writes
one ledger row that is never edited afterwards (a correction is a new row), and zips the trial files with their
evidence snapshots and reads the zip back. Nothing here touches the cluster; copying the snapshots out of Core's pod
is `snapshot_copy`.
"""
from __future__ import annotations

import dataclasses
import datetime
import json
import pathlib
import re
import zipfile
from collections.abc import Mapping, Sequence
from typing import Any

from evaluation.experiments.catalog import HELDOUT_CELLS

# The record fields that must equal the ledger header for a counted trial.
RECORD_FROZEN_KEYS = ("correlation_version", "abstain_threshold", "model")


class CheckpointError(RuntimeError):
    """A chunk's results could not be saved safely, and the chunk must not be called done."""


@dataclasses.dataclass(frozen=True)
class TrialSummary:
    trial_id: str
    experiment_id: str
    cell: str
    excluded: bool
    excluded_reason: str | None
    outcome: str
    predicted: str | None
    snapshot_id: str | None
    snapshot_hash: str | None
    problems: tuple[str, ...] = ()


@dataclasses.dataclass(frozen=True)
class Backup:
    path: pathlib.Path
    entries: int
    bytes: int


def cell_of(experiment_id: str) -> str:
    for cell, experiment in HELDOUT_CELLS.items():
        if experiment.experiment_id == experiment_id:
            return cell
    return "?"


def load_trial(path: pathlib.Path) -> dict[str, Any]:
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise CheckpointError(f"{path.name} cannot be read as a trial record: {error}") from error
    if not isinstance(record, dict):
        raise CheckpointError(f"{path.name} is not a trial record (a JSON object)")
    return record


def check_record(
    record: Mapping[str, Any],
    expected_id: str,
    header: Mapping[str, Any],
    *,
    counted: bool,
    expected_mode: str = "ai",
) -> list[str]:
    """Everything wrong with a record that the harness itself would not have noticed.

    A pilot only validates the apparatus, and an excluded trial does not count, so neither is held to the frozen
    values."""
    problems: list[str] = []
    if record.get("trial_id") != expected_id:
        problems.append(f"the file is named {expected_id} but the record says {record.get('trial_id')}")
    if record.get("excluded") and not record.get("excluded_reason"):
        problems.append("excluded with no reason written")
    if record.get("evidence_snapshot_id") and not record.get("snapshot_hash"):
        problems.append(f"snapshot {record['evidence_snapshot_id']} has no hash, so a copy cannot be verified")
    if counted and not record.get("excluded"):
        pipeline = record.get("pipeline") or {}
        if pipeline.get("diagnosis_mode") != expected_mode:
            problems.append(
                f"diagnosis_mode: recorded {pipeline.get('diagnosis_mode')!r}, the campaign runs in {expected_mode!r}"
            )
        for key in RECORD_FROZEN_KEYS:
            if pipeline.get(key) != header.get(key):
                problems.append(f"{key}: the ledger says {header.get(key)!r}, the record says {pipeline.get(key)!r}")
    return problems


def summarize(record: Mapping[str, Any], problems: Sequence[str]) -> TrialSummary:
    scoring = record.get("scoring") or {}
    experiment_id = (record.get("experiment") or {}).get("experiment_id", "?")
    return TrialSummary(
        trial_id=str(record.get("trial_id")),
        experiment_id=experiment_id,
        cell=cell_of(experiment_id),
        excluded=bool(record.get("excluded")),
        excluded_reason=record.get("excluded_reason"),
        outcome=str(scoring.get("outcome") or "?"),
        predicted=scoring.get("predicted_category"),
        snapshot_id=record.get("evidence_snapshot_id"),
        snapshot_hash=record.get("snapshot_hash"),
        problems=tuple(problems),
    )


# --- the ledger -------------------------------------------------------------------------------------------------


def _cell(text: object) -> str:
    """One table cell: one line, and no pipe that would read as a column break."""
    return " ".join(str(text).split()).replace("|", "\\|")


def _flag(problems: Sequence[str]) -> str:
    return f" [PROBLEM: {'; '.join(problems)}]" if problems else ""


def _utc(moment: datetime.datetime) -> str:
    return moment.astimezone(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M")


def ledger_row(
    chunk: str,
    start: datetime.datetime,
    end: datetime.datetime,
    summaries: Sequence[TrialSummary],
    host_events: str,
    commit: str,
) -> str:
    """One row of the ledger's chunk table. `commit` is the code the chunk ran on."""
    counted = [
        f"{item.trial_id}: {item.cell}, {item.outcome}{_flag(item.problems)}" for item in summaries if not item.excluded
    ]
    excluded = [
        f"{item.trial_id}: {item.excluded_reason}{_flag(item.problems)}" for item in summaries if item.excluded
    ]
    cells = [
        chunk,
        _utc(start),
        _utc(end),
        "; ".join(counted) or "none",
        "; ".join(excluded) or "none",
        host_events or "none",
        f"code {commit}",
    ]
    return "| " + " | ".join(_cell(cell) for cell in cells) + " |"


def _first_cell(line: str) -> str:
    return re.split(r"(?<!\\)\|", line)[1].strip()


def chunk_labels(ledger: pathlib.Path) -> set[str]:
    """The chunk labels that already have a row in the ledger's chunk table."""
    _, marker, chunks_section = ledger.read_bytes().decode("utf-8").partition("## Chunks")
    if not marker:
        return set()
    return {
        _first_cell(line)
        for line in chunks_section.splitlines()
        if line.lstrip().startswith("|") and not re.match(r"^\s*\|[\s|:-]*$", line)
    }


def refuse_taken_label(ledger: pathlib.Path, label: str) -> None:
    """A chunk that already has a row is refused: rows are never edited, and a correction is a new row that says
    what it corrects. Asked before a chunk runs, so the refusal does not come after an hour of trials."""
    if label in chunk_labels(ledger):
        raise CheckpointError(
            f"chunk {label} already has a row in the ledger: rows are never edited, so a correction is a new row"
        )


def append_ledger_row(ledger: pathlib.Path, row: str) -> None:
    """Appends a row to the end of the chunk table, refusing a chunk label that already has one."""
    text = ledger.read_bytes().decode("utf-8")
    newline = "\r\n" if "\r\n" in text else "\n"
    body = text.rstrip("\r\n")
    if "## Chunks" not in body or not body.splitlines()[-1].lstrip().startswith("|"):
        raise CheckpointError("the ledger does not end with the chunk table, so there is nowhere safe to append a row")
    refuse_taken_label(ledger, _first_cell(row))
    ledger.write_bytes((body + newline + row + newline).encode("utf-8"))


# --- the backup -------------------------------------------------------------------------------------------------


def verify_backup(archive_path: pathlib.Path, expected: Sequence[str]) -> None:
    """Reads the zip back: it opens, every entry's checksum holds, and every expected entry is in it."""
    try:
        with zipfile.ZipFile(archive_path) as archive:
            corrupt = archive.testzip()
            names = set(archive.namelist())
    except (zipfile.BadZipFile, OSError) as error:
        raise CheckpointError(f"{archive_path.name} is not a readable zip: {error}") from error
    if corrupt:
        raise CheckpointError(f"{archive_path.name}: the entry {corrupt} is corrupt")
    missing = [name for name in expected if name not in names]
    if missing:
        raise CheckpointError(f"{archive_path.name} lacks " + ", ".join(missing))


def make_backup(
    archive_path: pathlib.Path, trial_files: Sequence[pathlib.Path], snapshot_dirs: Sequence[pathlib.Path]
) -> Backup:
    """Zips the trial files and every file of each snapshot, reads the zip back, and only then puts it in place."""
    entries: dict[str, pathlib.Path] = {}
    for trial in trial_files:
        entries[f"trials/{trial.name}"] = trial
    for directory in snapshot_dirs:
        for source in sorted(path for path in directory.rglob("*") if path.is_file()):
            entries[f"snapshots/{directory.name}/{source.relative_to(directory).as_posix()}"] = source
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    partial = archive_path.with_name(archive_path.name + ".partial")
    try:
        with zipfile.ZipFile(partial, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, source in entries.items():
                archive.write(source, name)
    except OSError as error:
        raise CheckpointError(f"could not write the backup {archive_path.name}: {error}") from error
    verify_backup(partial, list(entries))
    partial.replace(archive_path)
    return Backup(archive_path, len(entries), archive_path.stat().st_size)
