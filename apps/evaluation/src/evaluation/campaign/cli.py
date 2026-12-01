"""The held-out campaign's command line: `python -m evaluation.campaign <command>`.

    status      what is done and what is next (reads files only, needs no cluster)
    preflight   run the checks a chunk would run, and stop
    chunk       run one chunk: preflight, the next trials, checkpoint
    checkpoint  secure trials whose chunk died before its own checkpoint

A counted chunk takes its slots from the pre-registered sequence in the ledger header and refuses to start while that
header is blank. A pilot (`--pilot --cells M1,L1`) runs named cells to validate the apparatus: nothing in it is counted,
its trials are numbered and stored apart, and it needs no header.

Exit codes: 0 ran as planned and everything was secured; 1 started but stopped early or could not secure something;
2 refused to start (a blank header, a taken label, a failed preflight, bad arguments).
"""
from __future__ import annotations

import argparse
import dataclasses
import datetime
import logging
import os
import pathlib
import sys
from collections.abc import Callable, Sequence
from typing import Any

from evaluation.campaign import chunk, plan, preregister
from evaluation.campaign.checkpoint import CheckpointError, refuse_taken_label
from evaluation.campaign.chunk import ChunkConfig, ChunkResult, NamedCheck, Services
from evaluation.campaign.plan import Slot
from evaluation.campaign.preflight import (
    Check,
    Probe,
    all_ok,
    chaos_daemon_on_every_node,
    code_matches_design,
    core_reachable,
    database_answers,
    disk_has_room,
    frozen_values_match,
    harness_mode_matches_core,
    kube_state_metrics_up,
    no_alert_firing,
    no_chaos_objects,
    no_scope_failures,
    previous_trial_aged_out,
    run_checks,
    target_has_samples,
    tempo_answers,
    worker_running,
)
from evaluation.campaign.probe import SubprocessProbe
from evaluation.campaign.running import LIVE_VERIFIED_KEYS, running_values
from evaluation.campaign.snapshot_copy import KubectlCopier
from evaluation.experiments.catalog import HELDOUT_CELLS, HELDOUT_SLOTS

# apps/evaluation/src/evaluation/campaign/cli.py -> apps/evaluation -> apps -> the repository root
PACKAGE_ROOT = pathlib.Path(__file__).resolve().parents[3]
REPO_ROOT = PACKAGE_ROOT.parents[1]
DEFAULT_LEDGER = REPO_ROOT / "docs" / "experiments" / "heldout-ledger.md"
DEFAULT_SNAPSHOTS_DIR = REPO_ROOT / "datasets" / "snapshots"
# Outside the repository: a backup that lives in the folder it protects is not one.
DEFAULT_BACKUP_DIR = REPO_ROOT.parent / "heldout-backups"
HELDOUT_TRIALS_DIR = PACKAGE_ROOT / "heldout_trials"
PILOT_TRIALS_DIR = PACKAGE_ROOT / "pilot_trials"
DEVELOPMENT_TRIALS_DIR = PACKAGE_ROOT / "trials"
PILOT_FIRST_TRIAL = 7001
DEFAULT_CORE_URL = "http://localhost:18000"
DEFAULT_COUNTED_TRIALS = 3  # about an hour of a ~17 minute trial

BuildServices = Callable[["Context"], Services]


class UsageError(ValueError):
    """The command cannot start as asked, and says why."""


@dataclasses.dataclass(frozen=True)
class Context:
    config: ChunkConfig
    header: dict[str, Any]
    slots: list[Slot]
    core_url: str
    database_url: str | None


# --- the checks -------------------------------------------------------------------------------------------------


def _services_under_test(slots: Sequence[Slot]) -> list[str]:
    found: set[str] = set()
    for slot in slots:
        fault = HELDOUT_CELLS[slot.cell].fault
        found.update({fault.service, fault.observed_service})
    return sorted(found)


def _targets_have_samples(probe: Probe, services: Sequence[str]) -> Check:
    name = "target has metric samples"
    results = [target_has_samples(probe, service) for service in services]
    return Check(name, all_ok(results), "; ".join(result.detail for result in results) or "no target")


def _previous_trial_aged_out(config: ChunkConfig) -> Check:
    """Looks in every trials folder, because the harness only looks in the one it is given."""
    from evaluation.runner import LOOKBACK_MINUTES

    folders = list(dict.fromkeys([config.trials_dir, HELDOUT_TRIALS_DIR, PILOT_TRIALS_DIR, DEVELOPMENT_TRIALS_DIR]))
    return previous_trial_aged_out(
        folders, datetime.datetime.now(datetime.timezone.utc), datetime.timedelta(minutes=LOOKBACK_MINUTES)
    )


def _database_check(context: Context) -> Callable[[Probe], Check]:
    url = context.database_url
    if url is None:
        return lambda probe: Check(
            "Postgres answers", False, "DATABASE_URL is not set: pass --database-url or set $DATABASE_URL"
        )
    return lambda probe: database_answers(probe, url)


def standard_chunk_checks(context: Context) -> list[NamedCheck]:
    """Everything a chunk needs true before its first injection."""
    config, header = context.config, context.header
    counted = config.counted
    design_commit = header.get("design_commit") if counted else None
    expects_ai = config.expected_mode == "ai"
    services = _services_under_test(context.slots)
    return [
        (
            "no trials waiting for a checkpoint",
            lambda probe: chunk.no_uncheckpointed_trials(config.trials_dir, config.ledger_path),
        ),
        ("previous trial's telemetry has aged out", lambda probe: _previous_trial_aged_out(config)),
        ("code is the pre-registered code", lambda probe: code_matches_design(probe, design_commit)),
        (
            "frozen values match the ledger",
            lambda probe: frozen_values_match(
                header,
                running_values(probe) if counted else {},
                counted=counted,
                keys=LIVE_VERIFIED_KEYS,
                filled=plan.header_is_filled(header),
            ),
        ),
        ("disk has room", disk_has_room),
        ("Core answers", lambda probe: core_reachable(probe, context.core_url)),
        ("Postgres answers", _database_check(context)),
        ("Tempo answers", tempo_answers),
        ("no scope failures in Core's log", no_scope_failures),
        ("no chaos objects left", no_chaos_objects),
        ("chaos-daemon on every node", chaos_daemon_on_every_node),
        ("no alert firing", no_alert_firing),
        ("kube-state-metrics reporting", kube_state_metrics_up),
        ("target has metric samples", lambda probe: _targets_have_samples(probe, services)),
        ("AI worker running", lambda probe: worker_running(probe, required=expects_ai)),
        ("harness mode matches Core", lambda probe: harness_mode_matches_core(probe, config.expected_mode)),
    ]


def standard_trial_checks(context: Context, slot: Slot) -> list[NamedCheck]:
    """The cheap checks before each trial after the first. The alert check is left out on purpose: the trial that
    just finished left its own alert firing or resolving, and the harness already waits for that to age out."""
    expects_ai = context.config.expected_mode == "ai"
    return [
        ("no chaos objects left", no_chaos_objects),
        ("Tempo answers", tempo_answers),
        ("no scope failures in Core's log", no_scope_failures),
        ("AI worker running", lambda probe: worker_running(probe, required=expects_ai)),
    ]


# --- the real services ------------------------------------------------------------------------------------------


class _LazyHarness:
    """The live harness, built on first use: `checkpoint` and `preflight` never need it, and building it loads the
    cluster configuration."""

    def __init__(self, context: Context) -> None:
        self._context = context
        self._harness: Any = None

    def run_suite(self, experiments: list[Any], start_index: int = 1) -> list[dict[str, Any]]:
        if self._harness is None:
            from evaluation.runner import HarnessConfig, LiveHarness

            if self._context.database_url is None:
                raise UsageError("DATABASE_URL is not set: pass --database-url or set $DATABASE_URL")
            self._harness = LiveHarness(
                HarnessConfig(
                    database_url=self._context.database_url,
                    core_url=self._context.core_url,
                    trials_dir=self._context.config.trials_dir,
                )
            )
        result: list[dict[str, Any]] = self._harness.run_suite(experiments, start_index=start_index)
        return result


def default_services(context: Context) -> Services:
    snapshots = context.config.snapshots_dir
    snapshots.mkdir(parents=True, exist_ok=True)
    return Services(
        probe=SubprocessProbe(repo=REPO_ROOT, disk_path=snapshots),
        harness=_LazyHarness(context),
        copier=KubectlCopier(),
        now=lambda: datetime.datetime.now(datetime.timezone.utc),
        chunk_checks=standard_chunk_checks(context),
        trial_checks=lambda slot: standard_trial_checks(context, slot),
    )


# --- arguments --------------------------------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="evaluation.campaign", description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)

    def paths(command: argparse.ArgumentParser) -> None:
        command.add_argument("--ledger", type=pathlib.Path, default=DEFAULT_LEDGER)
        command.add_argument("--trials-dir", type=pathlib.Path, default=None, help="default depends on --pilot")

    def chunky(command: argparse.ArgumentParser, *, label_required: bool) -> None:
        paths(command)
        command.add_argument("--label", required=label_required, default="-", help="the ledger's chunk label")
        command.add_argument("--pilot", action="store_true", help="validate the apparatus; nothing is counted")
        command.add_argument("--cells", default=None, help="pilot only: cells to run, in order, e.g. M1,L1,C1")
        command.add_argument("--trials", type=int, default=None, help="most trials to run (counted default 3)")
        command.add_argument("--minutes", type=float, default=60.0, help="start no trial that would not fit")
        command.add_argument("--trial-minutes", type=float, default=20.0, help="what one trial is expected to cost")
        command.add_argument("--snapshots-dir", type=pathlib.Path, default=DEFAULT_SNAPSHOTS_DIR)
        command.add_argument("--backup-dir", type=pathlib.Path, default=DEFAULT_BACKUP_DIR)
        command.add_argument("--database-url", default=os.environ.get("DATABASE_URL"))
        command.add_argument("--core-url", default=os.environ.get("CORE_URL", DEFAULT_CORE_URL))
        command.add_argument("--commit-trailer", default=None, help="a trailer line for the checkpoint commit")

    paths(commands.add_parser("status", help="what is done and what is next"))
    chunky(commands.add_parser("preflight", help="run the preflight checks and stop"), label_required=False)
    chunky(commands.add_parser("chunk", help="run one chunk"), label_required=True)
    checkpoint = commands.add_parser("checkpoint", help="secure trials the ledger does not mention yet")
    chunky(checkpoint, label_required=True)
    checkpoint.add_argument("trial_ids", nargs="*", help="default: every trial file the ledger does not mention")

    pre = commands.add_parser("preregister", help="fill in the ledger header before the first counted trial")
    pre.add_argument("--ledger", type=pathlib.Path, default=DEFAULT_LEDGER)
    pre.add_argument("--backup-dir", type=pathlib.Path, default=DEFAULT_BACKUP_DIR)
    pre.add_argument("--model", default=preregister.DEFAULT_MODEL)
    pre.add_argument("--retrieval-store", default=preregister.DEFAULT_RETRIEVAL_STORE)
    pre.add_argument("--knowledge-versions", default=preregister.DEFAULT_KNOWLEDGE_VERSIONS)
    pre.add_argument("--memory-epoch-start", default=preregister.DEFAULT_MEMORY_EPOCH_START)
    pre.add_argument("--seed-start", type=int, default=preregister.SEED_START)
    pre.add_argument("--max-class-run", type=int, default=preregister.MAX_CLASS_RUN)
    pre.add_argument(
        "--kube-context",
        default=None,
        help="the kubectl context to read the running system from (the default context may be another cluster)",
    )
    pre.add_argument("--write", action="store_true", help="write the header into the ledger (default: a dry run)")
    return parser


def _header_of(ledger: pathlib.Path) -> dict[str, Any]:
    return plan.read_header(ledger.read_text(encoding="utf-8"))


def _context(args: argparse.Namespace, *, with_slots: bool) -> Context:
    counted = not args.pilot
    trials_dir = args.trials_dir or (HELDOUT_TRIALS_DIR if counted else PILOT_TRIALS_DIR)
    slots: list[Slot] = []
    header: dict[str, Any] = {}
    if counted:
        header = _header_of(args.ledger)
        if not plan.header_is_filled(header):
            raise UsageError(
                "the ledger header is blank: pre-registration has not happened, so a counted chunk cannot start "
                "(a pilot can: --pilot --cells M1,L1)"
            )
        max_trials = args.trials or DEFAULT_COUNTED_TRIALS
        if with_slots:
            slots = plan.next_slots(plan.sequence_from_header(header), trials_dir, max_trials)
    else:
        cells = [cell.strip() for cell in (args.cells or "").split(",") if cell.strip()]
        if not cells and with_slots:
            raise UsageError("a pilot needs --cells (for example --cells M1,L1)")
        unknown = [cell for cell in cells if cell not in HELDOUT_CELLS]
        if unknown:
            raise UsageError(f"unknown cell(s): {', '.join(unknown)}; the cells are {', '.join(HELDOUT_CELLS)}")
        slots = [Slot(position, cell, HELDOUT_CELLS[cell].experiment_id) for position, cell in enumerate(cells, 1)]
        max_trials = args.trials or max(len(cells), 1)
    config = ChunkConfig(
        label=args.label,
        counted=counted,
        max_trials=max_trials,
        budget=datetime.timedelta(minutes=args.minutes),
        trial_estimate=datetime.timedelta(minutes=args.trial_minutes),
        trials_dir=trials_dir,
        snapshots_dir=args.snapshots_dir,
        backup_dir=args.backup_dir,
        ledger_path=args.ledger,
        first_trial_number=plan.HELDOUT_FIRST_TRIAL if counted else PILOT_FIRST_TRIAL,
        commit_trailer=args.commit_trailer,
    )
    return Context(config, header, slots, args.core_url, args.database_url)


# --- reports ----------------------------------------------------------------------------------------------------


def render_checks(results: Sequence[Check]) -> str:
    return "\n".join(f"  {'PASS' if result.ok else 'FAIL'}  {result.name}: {result.detail}" for result in results)


def _what_happened(item: Any) -> str:
    return f"excluded: {item.excluded_reason}" if item.excluded else f"{item.cell}, {item.outcome}"


def render_result(result: ChunkResult) -> str:
    lines = [f"chunk {result.label}: {result.status} ({result.stop_reason})"]
    if result.status == "preflight failed":
        lines.append(render_checks(result.checks))
        return "\n".join(lines)
    lines.append(f"  preflight: {sum(check.ok for check in result.checks)}/{len(result.checks)} checks passed")
    for item in result.summaries:
        flag = f" [PROBLEM: {'; '.join(item.problems)}]" if item.problems else ""
        lines.append(f"  {item.trial_id}: {_what_happened(item)}{flag}")
    for copy in result.copies:
        lines.append(f"  snapshot {copy.snapshot_id or '-'} ({copy.trial_id}): {copy.status} {copy.detail}".rstrip())
    if result.backup:
        lines.append(f"  backup: {result.backup.path} ({result.backup.entries} files, {result.backup.bytes} bytes)")
    if result.row:
        lines.append(f"  ledger row: {result.row}")
    if result.commit:
        lines.append(f"  committed as {result.commit} (not pushed)")
    return "\n".join(lines)


def _exit_code(result: ChunkResult) -> int:
    if result.status == "preflight failed":
        return 2
    if result.status == "no trials ran":
        return 0
    return 0 if result.ok else 1


# --- commands ---------------------------------------------------------------------------------------------------


def _status(args: argparse.Namespace) -> int:
    trials_dir = args.trials_dir or HELDOUT_TRIALS_DIR
    header = _header_of(args.ledger)
    total = sum(HELDOUT_SLOTS.values())
    print("Held-out campaign status")
    if not plan.header_is_filled(header):
        print(f"  ledger header: BLANK (pre-registration has not happened); the plan is {total} trials:")
        for cell, planned in HELDOUT_SLOTS.items():
            print(f"    {cell}: 0/{planned}")
    else:
        sequence = plan.sequence_from_header(header)
        counts = plan.good_counts(trials_dir)
        done = {cell: min(counts[HELDOUT_CELLS[cell].experiment_id], planned) for cell, planned in HELDOUT_SLOTS.items()}
        print(f"  ledger header: filled (design {header['design_commit']}, seed {header['sequence_seed']})")
        print(f"  progress: {sum(done.values())}/{total} good trials")
        for cell, planned in HELDOUT_SLOTS.items():
            print(f"    {cell}: {done[cell]}/{planned}")
        upcoming = plan.next_slots(sequence, trials_dir, 6)
        print("  next: " + (", ".join(f"#{slot.position} {slot.cell}" for slot in upcoming) or "nothing, the sequence is complete"))
    waiting = chunk.uncheckpointed_trials(trials_dir, args.ledger)
    if waiting:
        print(f"  waiting for a checkpoint: {', '.join(waiting)} (run the checkpoint command)")
    return 0


def _preflight(args: argparse.Namespace, build_services: BuildServices) -> int:
    services = build_services(_context(args, with_slots=True))
    results = run_checks(services.chunk_checks, services.probe)
    print(render_checks(results))
    return 0 if all_ok(results) else 1


def _chunk(args: argparse.Namespace, build_services: BuildServices) -> int:
    context = _context(args, with_slots=True)
    result = chunk.run_chunk(context.config, context.slots, context.header, build_services(context))
    print(render_result(result))
    return _exit_code(result)


def _checkpoint(args: argparse.Namespace, build_services: BuildServices) -> int:
    context = _context(args, with_slots=False)
    waiting = list(args.trial_ids) or chunk.uncheckpointed_trials(context.config.trials_dir, context.config.ledger_path)
    if not waiting:
        print("nothing is waiting for a checkpoint")
        return 0
    refuse_taken_label(context.config.ledger_path, context.config.label)
    outcome = chunk.checkpoint_trials(context.config, context.header, waiting, build_services(context))
    for item in outcome.summaries:
        print(f"  {item.trial_id}: {_what_happened(item)}")
    print(f"  ledger row: {outcome.row}")
    print(f"  committed as {outcome.commit} (not pushed)")
    return 0 if all(copy.ok for copy in outcome.copies) else 1


def _preregister(args: argparse.Namespace, make_probe: Callable[[], Probe] | None) -> int:
    probe = (
        make_probe()
        if make_probe
        else SubprocessProbe(repo=REPO_ROOT, disk_path=REPO_ROOT, kube_context=args.kube_context)
    )
    result = preregister.preregister(
        probe,
        args.ledger,
        backup_dir=args.backup_dir,
        write=args.write,
        model=args.model,
        retrieval_store=args.retrieval_store,
        knowledge_versions=args.knowledge_versions,
        memory_epoch_start=args.memory_epoch_start,
        seed_start=args.seed_start,
        max_run=args.max_class_run,
    )
    header = result.header
    print("Pre-registration " + ("WRITTEN to the ledger" if result.written else "(dry run: nothing written)"))
    print(f"  design commit    {header['design_commit'][:12]} (the code the campaign runs on)")
    print(
        f"  frozen values    threshold {header['abstain_threshold']}, rules {header['correlation_version']}, "
        f"prompt {header['prompt_version']}, embedder {header['embedder']}"
    )
    print(f"  Core image       {header['core_image_id']}")
    print(f"  watcher image    {header['watcher_image_id']}")
    print(f"  model, store     {header['model']}, {header['retrieval_store']}; memory epoch {header['memory_epoch_start']}")
    print(f"  shuffle          seed {header['sequence_seed']}, digest {header['sequence_digest'][:16]}")
    print(f"  order            {' '.join(header['sequence'])}")
    if not result.written:
        print("This was a dry run. Re-run with --write to fill the ledger (a filled header is never overwritten).")
        return 0
    print("Nothing was committed or tagged. Next, by hand:")
    for step in result.next_steps:
        print(f"  {step}")
    return 0


def main(
    argv: Sequence[str] | None = None,
    *,
    build_services: BuildServices | None = None,
    make_probe: Callable[[], Probe] | None = None,
) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    args = build_parser().parse_args(argv)
    builder = build_services or default_services
    try:
        if args.command == "preregister":
            return _preregister(args, make_probe)
        if args.command == "status":
            return _status(args)
        if args.command == "preflight":
            return _preflight(args, builder)
        if args.command == "chunk":
            return _chunk(args, builder)
        return _checkpoint(args, builder)
    except (UsageError, CheckpointError, plan.HeaderError, preregister.PreregistrationError) as error:
        print(f"refused: {error}", file=sys.stderr)
        return 2
