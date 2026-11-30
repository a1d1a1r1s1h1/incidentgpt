"""One chunk of the held-out campaign: a preflight, the next few trials of the pre-registered sequence, a checkpoint.

The discipline, in the order it matters:

* Nothing is injected unless the preflight passes, and a chunk whose label already has a ledger row is refused before
  it starts, not after an hour of trials.
* Before each trial after the first, the cheap checks run again (a fault that left a chaos object behind, an alert that
  started firing, Tempo going down mid-chunk).
* A stop rule (an excluded trial, a record made under other values, a failed check, the time budget) ends the chunk.
  It never loses the trials that already finished: they are checkpointed, and the reason is written in the ledger row.
* An interrupt (Ctrl-C) takes the same path. Only a trial that was running and left no record is lost, and its slot
  stays open for the next chunk (`plan.next_slots` reads what is left from the trial files).
* The checkpoint (`checkpoint_trials`) is a function of the trial files alone, so a chunk whose process died after the
  trials but before the checkpoint is recovered by running it on the trial ids the ledger does not mention yet.
"""
from __future__ import annotations

import dataclasses
import datetime
import pathlib
import re
from collections.abc import Callable, Sequence
from typing import Any, Protocol

from evaluation.campaign.checkpoint import (
    Backup,
    CheckpointError,
    TrialSummary,
    append_ledger_row,
    check_record,
    ledger_row,
    load_trial,
    make_backup,
    refuse_taken_label,
    summarize,
)
from evaluation.campaign.plan import Slot
from evaluation.campaign.preflight import Check, Probe, all_ok, run_checks
from evaluation.campaign.snapshot_copy import Copier, CopyResult, copy_snapshots, find_core_pod
from evaluation.experiments.catalog import HELDOUT_CELLS

NamedCheck = tuple[str, Callable[[Probe], Check]]
TRIAL_FILE = re.compile(r"^TRIAL-(\d+)\.json$")


class Harness(Protocol):
    def run_suite(self, experiments: list[Any], start_index: int = 1) -> list[dict[str, Any]]: ...


@dataclasses.dataclass(frozen=True)
class ChunkConfig:
    label: str
    counted: bool  # False for a pilot: it validates the apparatus, and nothing in it is counted
    max_trials: int
    budget: datetime.timedelta
    trial_estimate: datetime.timedelta
    trials_dir: pathlib.Path
    snapshots_dir: pathlib.Path
    backup_dir: pathlib.Path
    ledger_path: pathlib.Path
    first_trial_number: int
    expected_mode: str = "ai"
    commit_trailer: str | None = None


@dataclasses.dataclass
class Services:
    """Everything outside the loop, so the loop can be tested without a cluster."""

    probe: Probe
    harness: Harness
    copier: Copier
    now: Callable[[], datetime.datetime]
    chunk_checks: Sequence[NamedCheck]
    trial_checks: Callable[[Slot], Sequence[NamedCheck]]


@dataclasses.dataclass(frozen=True)
class CheckpointOutcome:
    summaries: list[TrialSummary]
    copies: list[CopyResult]
    backup: Backup
    row: str
    commit: str
    host_events: list[str]


@dataclasses.dataclass(frozen=True)
class ChunkResult:
    label: str
    status: str  # complete | stopped | interrupted | preflight failed | no trials ran
    stop_reason: str
    started: datetime.datetime
    ended: datetime.datetime
    checks: list[Check] = dataclasses.field(default_factory=list)
    summaries: list[TrialSummary] = dataclasses.field(default_factory=list)
    copies: list[CopyResult] = dataclasses.field(default_factory=list)
    backup: Backup | None = None
    row: str | None = None
    commit: str | None = None

    @property
    def ok(self) -> bool:
        """The chunk ran as planned and everything it produced was secured."""
        return self.status == "complete" and all(copy.ok for copy in self.copies)


# --- what is on disk --------------------------------------------------------------------------------------------


def next_trial_number(trials_dir: pathlib.Path, first: int) -> int:
    """One past the highest recorded trial number, and never below `first`. Trial ids name the file a record is
    written to, so reusing a number would overwrite a result."""
    highest = 0
    for path in trials_dir.glob("TRIAL-*.json"):
        match = TRIAL_FILE.match(path.name)
        if match:
            highest = max(highest, int(match.group(1)))
    return max(first, highest + 1)


def uncheckpointed_trials(trials_dir: pathlib.Path, ledger_path: pathlib.Path) -> list[str]:
    """Trial files the ledger does not mention: the work of a chunk that died before its checkpoint."""
    mentioned = set(re.findall(r"TRIAL-\d+", ledger_path.read_text(encoding="utf-8")))
    on_disk = sorted(path.stem for path in trials_dir.glob("TRIAL-*.json") if TRIAL_FILE.match(path.name))
    return [trial_id for trial_id in on_disk if trial_id not in mentioned]


def no_uncheckpointed_trials(trials_dir: pathlib.Path, ledger_path: pathlib.Path) -> Check:
    name = "no trials waiting for a checkpoint"
    waiting = uncheckpointed_trials(trials_dir, ledger_path)
    if waiting:
        return Check(name, False, f"{', '.join(waiting)} not in the ledger: run the checkpoint command first")
    return Check(name, True, "every trial file is in the ledger")


# --- the checkpoint ---------------------------------------------------------------------------------------------


def _parse(moment: str) -> datetime.datetime:
    return datetime.datetime.fromisoformat(moment)


def _commit_message(config: ChunkConfig, summaries: Sequence[TrialSummary], code: str) -> str:
    kind = "heldout" if config.counted else "heldout-pilot"
    counted = "; ".join(f"{item.trial_id} ({item.cell}, {item.outcome})" for item in summaries if not item.excluded)
    excluded = "; ".join(f"{item.trial_id} ({item.excluded_reason})" for item in summaries if item.excluded)
    lines = [
        f"data({kind}): chunk {config.label} checkpoint",
        "",
        f"Trials: {counted or 'none'}",
        f"Excluded: {excluded or 'none'}",
        f"Code: {code}",
    ]
    if config.commit_trailer:
        lines += ["", config.commit_trailer]
    return "\n".join(lines)


def checkpoint_trials(
    config: ChunkConfig,
    header: dict[str, Any],
    trial_ids: Sequence[str],
    services: Services,
    *,
    started: datetime.datetime | None = None,
    ended: datetime.datetime | None = None,
    host_events: Sequence[str] = (),
) -> CheckpointOutcome:
    """Secures the trials: checks each record, copies and verifies their snapshots, zips and reads the zip back,
    appends the ledger row, and commits the trial files with the ledger (never pushing). It depends on the trial files
    alone, so it also recovers a chunk whose process died before its own checkpoint."""
    paths = [config.trials_dir / f"{trial_id}.json" for trial_id in trial_ids]
    records = [load_trial(path) for path in paths]
    summaries = [
        summarize(
            record,
            check_record(record, trial_id, header, counted=config.counted, expected_mode=config.expected_mode),
        )
        for record, trial_id in zip(records, trial_ids, strict=True)
    ]
    start = started or min(_parse(record["started_at"]) for record in records)
    end = ended or max(_parse(record["completed_at"]) for record in records)

    events = list(host_events)
    try:
        copies = copy_snapshots(summaries, config.snapshots_dir, services.copier, find_core_pod(services.probe))
    except CheckpointError as error:  # no Core pod to copy from: every snapshot is unsecured, and the row says so
        copies = [CopyResult(item.trial_id, item.snapshot_id, "failed", str(error)) for item in summaries if item.snapshot_id]
    events += [f"snapshot copy failed for {copy.trial_id}: {copy.detail}" for copy in copies if not copy.ok]

    secured = [config.snapshots_dir / copy.snapshot_id for copy in copies if copy.ok and copy.snapshot_id]
    archive = config.backup_dir / f"chunk-{config.label}-{start.astimezone(datetime.timezone.utc):%Y%m%dT%H%MZ}.zip"
    backup = make_backup(archive, paths, secured)

    code = services.probe.git(["rev-parse", "--short", "HEAD"]).strip()
    row = ledger_row(config.label, start, end, summaries, "; ".join(events) or "none", code)
    append_ledger_row(config.ledger_path, row)
    services.probe.git(["add", "--", str(config.trials_dir), str(config.ledger_path)])
    services.probe.git(["commit", "-m", _commit_message(config, summaries, code)])
    commit = services.probe.git(["rev-parse", "--short", "HEAD"]).strip()
    return CheckpointOutcome(summaries, copies, backup, row, commit, events)


# --- the chunk --------------------------------------------------------------------------------------------------


def _failed(results: Sequence[Check]) -> str:
    return "; ".join(f"{result.name}: {result.detail}" for result in results if not result.ok)


def run_chunk(
    config: ChunkConfig, slots: Sequence[Slot], header: dict[str, Any], services: Services
) -> ChunkResult:
    refuse_taken_label(config.ledger_path, config.label)
    started = services.now()
    checks = run_checks(services.chunk_checks, services.probe)
    if not all_ok(checks):
        return ChunkResult(config.label, "preflight failed", _failed(checks), started, services.now(), checks)

    ran: list[str] = []
    status, stop_reason = "complete", "every planned trial ran"
    try:
        for slot in slots[: config.max_trials]:
            if ran:
                if services.now() - started + config.trial_estimate > config.budget:
                    status, stop_reason = "stopped", "time budget: another trial would not fit"
                    break
                between = run_checks(services.trial_checks(slot), services.probe)
                if not all_ok(between):
                    status, stop_reason = "stopped", _failed(between)
                    break
            number = next_trial_number(config.trials_dir, config.first_trial_number)
            trial_id = f"TRIAL-{number:04d}"
            services.harness.run_suite([HELDOUT_CELLS[slot.cell]], start_index=number)
            try:
                record = load_trial(config.trials_dir / f"{trial_id}.json")
            except CheckpointError as error:
                status, stop_reason = "stopped", f"{trial_id} left no readable record: {error}"
                break
            ran.append(trial_id)
            if record.get("excluded"):
                status, stop_reason = "stopped", f"{trial_id} was excluded: {record.get('excluded_reason')}"
                break
            problems = check_record(
                record, trial_id, header, counted=config.counted, expected_mode=config.expected_mode
            )
            if problems:
                status, stop_reason = "stopped", f"{trial_id} was recorded under other values: {'; '.join(problems)}"
                break
    except KeyboardInterrupt:
        status, stop_reason = "interrupted", "interrupted by the operator"

    ended = services.now()
    if not ran:
        status = "no trials ran" if status == "complete" else status
        return ChunkResult(config.label, status, stop_reason, started, ended, checks)

    events = [] if status == "complete" else [f"chunk {status}: {stop_reason}"]
    outcome = checkpoint_trials(config, header, ran, services, started=started, ended=ended, host_events=events)
    return ChunkResult(
        config.label,
        status,
        stop_reason,
        started,
        ended,
        checks,
        outcome.summaries,
        outcome.copies,
        outcome.backup,
        outcome.row,
        outcome.commit,
    )
