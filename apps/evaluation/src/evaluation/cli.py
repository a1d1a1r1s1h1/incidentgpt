"""Evaluation harness entry point.

Runs against a live cluster, so it needs a reachable Postgres and
IncidentGPT Core. Both are normally port-forwarded:

    kubectl -n incidentgpt port-forward svc/postgres 15432:5432
    kubectl -n incidentgpt port-forward svc/incidentgpt-core 18000:8000
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import pathlib

from evaluation.experiments.catalog import EXPERIMENTS, HELDOUT_CELLS
from evaluation.replay import configurations as replay_configurations
from evaluation.replay import runner as replay_runner
from evaluation.reports import compare as reports_compare
from evaluation.reports import threshold as reports_threshold
from evaluation.reports.generate import write_report
from evaluation.runner import HarnessConfig, LiveHarness

DEFAULT_CORE_URL = "http://localhost:18000"
PACKAGE_ROOT = pathlib.Path(__file__).resolve().parents[2]
# apps/evaluation -> apps -> repo root. Snapshots live in the
# monorepo's shared datasets/ directory (per the design spec's
# Repository Structure), not inside this package.
REPO_ROOT = PACKAGE_ROOT.parents[1]
DEFAULT_SNAPSHOTS_DIR = REPO_ROOT / "datasets" / "snapshots"
DEFAULT_REPLAY_DIR = PACKAGE_ROOT / "replay_trials"


def pending_experiments(
    selected_ids: list[str],
    trials_dir: pathlib.Path,
    target: int,
    version: str | None = None,
) -> tuple[list[str], str | None, dict[str, int]]:
    """Which experiments still owe trials, and how many each has.

    Resumability is the point. A suite is hours long and the machine
    running it will not reliably stay awake for all of them, so the
    unit of loss on an interruption should be one trial rather than the
    whole run. Re-running the same command picks up the shortfall.

    Only trials at the same pipeline version count, and excluded trials
    do not count at all -- a trial thrown out for a contaminated window
    or a fault that never injected has not measured anything, so it
    cannot discharge the obligation to run one.
    """
    records = []
    for path in sorted(trials_dir.glob("TRIAL-*.json")):
        try:
            records.append(json.loads(path.read_text(encoding="utf-8")))
        except Exception:
            continue

    if version is None:
        versions = {
            record["pipeline"].get("correlation_version")
            for record in records
            if record["pipeline"].get("correlation_version")
        }
        version = max(versions) if versions else None

    counts = {experiment_id: 0 for experiment_id in selected_ids}
    for record in records:
        experiment_id = record["experiment"]["experiment_id"]
        if experiment_id not in counts or record.get("excluded"):
            continue
        if version is not None and record["pipeline"].get("correlation_version") != version:
            continue
        counts[experiment_id] += 1

    pending: list[str] = []
    for experiment_id in selected_ids:
        pending.extend([experiment_id] * max(0, target - counts[experiment_id]))
    return pending, version, counts


def next_trial_index(trials_dir: pathlib.Path) -> int:
    """One past the highest recorded trial number.

    Trial ids name the file a record is written to, so starting from a
    fixed default would overwrite existing records the moment a run is
    resumed -- destroying the very results the resume is meant to
    preserve.
    """
    highest = 0
    for path in trials_dir.glob("TRIAL-*.json"):
        try:
            highest = max(highest, int(path.stem.split("-")[1]))
        except (IndexError, ValueError):
            continue
    return highest + 1


def _knowledge_index_for(configuration: str):
    """The design spec's table says llm_rag and full see retrieved
    knowledge and llm_only/rules_llm do not -- that distinction lives
    entirely in whether the ReasoningEngine instance handed to
    configurations.run() was built with a knowledge_index, since
    engine.reason() gates retrieval on nothing else. Building one
    engine per CLI invocation regardless of which row was asked for
    would have made llm_rag and llm_only behave identically.

    HashingEmbedder is deterministic and dependency-free -- no
    external embedding API, so this costs nothing extra whichever
    provider is doing the reasoning."""
    if configuration not in (
        replay_configurations.LLM_RAG,
        replay_configurations.FULL,
        replay_configurations.FULL_NO_MEMORY,
    ):
        return None
    from incidentgpt.rag.corpus import load_corpus
    from incidentgpt.rag.embeddings import HashingEmbedder
    from incidentgpt.rag.retrieval import KnowledgeIndex

    runbooks_root = REPO_ROOT / "knowledge" / "runbooks"
    return KnowledgeIndex(load_corpus(runbooks_root), HashingEmbedder())


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="evaluation")
    # No default: the URL carries the database password, which lives in the cluster Secret, not in the code.
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL"))
    parser.add_argument("--core-url", default=os.environ.get("CORE_URL", DEFAULT_CORE_URL))
    parser.add_argument("--trials-dir", type=pathlib.Path, default=PACKAGE_ROOT / "trials")
    parser.add_argument("--reports-dir", type=pathlib.Path, default=PACKAGE_ROOT / "reports_out")

    subparsers = parser.add_subparsers(dest="command", required=True)

    run = subparsers.add_parser("run", help="run trials against the live cluster")
    run.add_argument("experiments", nargs="+", help="experiment ids, or 'all'")
    run.add_argument("--repeat", type=int, default=1)
    run.add_argument(
        "--start-index",
        type=int,
        help="first trial number (default: one past the highest already recorded)",
    )
    run.add_argument(
        "--target-per-experiment",
        type=int,
        help=(
            "run only the shortfall needed to reach N good trials per experiment "
            "at --pipeline-version. Re-running the same command resumes rather "
            "than duplicating, so an interrupted suite can be picked up freely."
        ),
    )
    run.add_argument(
        "--pipeline-version",
        help="correlation version to count towards --target-per-experiment "
        "(defaults to the newest present in the trials directory)",
    )

    subparsers.add_parser("report", help="summarize recorded trials")
    subparsers.add_parser("list", help="list available experiments")

    replay = subparsers.add_parser(
        "replay",
        help="offline: replay every local trial's frozen snapshot against one pipeline "
        "configuration -- no cluster, no fault injection",
    )
    replay.add_argument(
        "configuration", choices=replay_configurations.CONFIGURATIONS
    )
    replay.add_argument("--snapshots-dir", type=pathlib.Path, default=DEFAULT_SNAPSHOTS_DIR)
    replay.add_argument("--replay-dir", type=pathlib.Path, default=DEFAULT_REPLAY_DIR)
    replay.add_argument(
        "--provider",
        choices=("none", "claude", "ollama", "lovable"),
        default="none",
        help="'claude' constructs a real Anthropic provider for the LLM-based "
        "configurations -- requires credentials and will make live API calls, "
        "one per replayed trial. 'ollama' talks to a locally running Ollama "
        "server -- free, no credentials, needs `ollama serve` up and the model "
        "already pulled. 'lovable' calls Gemini Flash through the Lovable app's "
        "/api/reason route (ADR-009): needs INCIDENTGPT_REASONING_PROXY_TOKEN, sends "
        "each trial's evidence to Lovable and Google, and uses Lovable AI credits. "
        "'none' (default) runs rules_only for real and records "
        "every LLM-based configuration as excluded rather than guessing.",
    )
    replay.add_argument(
        "--ollama-model",
        default="qwen2.5:7b-instruct",
        help="model tag to use when --provider ollama (default: qwen2.5:7b-instruct)",
    )
    replay.add_argument(
        "--lovable-model",
        default="google/gemini-3.8-flash",
        help="model to pin when --provider lovable (default: google/gemini-3.8-flash)",
    )

    compare = subparsers.add_parser(
        "compare", help="ablation comparison: live and replayed configurations, side by side"
    )
    compare.add_argument("--replay-dir", type=pathlib.Path, default=DEFAULT_REPLAY_DIR)

    tune = subparsers.add_parser(
        "tune",
        help="offline sweep of the abstention threshold over the stored trials (no cluster needed)",
    )
    tune.add_argument("--min", dest="lowest", type=float, default=0.20)
    tune.add_argument("--max", dest="highest", type=float, default=0.60)
    tune.add_argument("--step", type=float, default=0.05)
    return parser


def expand_experiments(requested: list[str]) -> list[str]:
    """The experiment ids a `run` command means. `all` is the development experiments.

    The held-out cells (docs/experiments/heldout-campaign.md) are left out of `all` on purpose: a held-out
    condition run once as a development trial is used up and can no longer be held out. They are run only by name,
    which is how the campaign's chunk runner asks for them.
    """
    if requested == ["all"]:
        heldout = {experiment.experiment_id for experiment in HELDOUT_CELLS.values()}
        return [experiment_id for experiment_id in EXPERIMENTS if experiment_id not in heldout]
    return list(requested)


def threshold_grid(lowest: float, highest: float, step: float) -> list[float]:
    """The thresholds to try, `lowest` to `highest` inclusive, rounded so 0.35 stays 0.35."""
    if step <= 0 or highest < lowest:
        raise SystemExit("--step must be positive and --max at least --min")
    grid, value = [], lowest
    while value <= highest + 1e-9:
        grid.append(round(value, 4))
        value += step
    return grid


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    args = build_parser().parse_args(argv)

    if args.command == "list":
        for experiment_id, experiment in sorted(EXPERIMENTS.items()):
            print(f"{experiment_id}: {experiment.description}")
        return 0

    if args.command == "replay":
        reasoning_engine = None
        if args.provider == "claude":
            # Constructed, not called, until a scored trial actually
            # needs a diagnosis -- but every replayed trial for an
            # LLM-based configuration will need one, so choosing
            # "claude" here does mean this run makes live API calls.
            from incidentgpt.reasoning.engine import ReasoningEngine
            from incidentgpt.reasoning.provider import ClaudeProvider

            reasoning_engine = ReasoningEngine(
                ClaudeProvider(), knowledge_index=_knowledge_index_for(args.configuration)
            )
        elif args.provider == "ollama":
            # Free and local, but still a real model call per trial --
            # this can take minutes across a full replay run depending
            # on how many LLM-based trials there are and whether the
            # model is already warm.
            from incidentgpt.reasoning.engine import ReasoningEngine
            from incidentgpt.reasoning.provider import OllamaProvider

            reasoning_engine = ReasoningEngine(
                # Replay has no live-triage latency budget, and a
                # reasoning turn's context grows with each evidence
                # drill-down -- 300s (the provider's live-use default)
                # has been observed to time out mid-run on this hardware
                # once a turn's context gets long enough.
                OllamaProvider(model=args.ollama_model, timeout_seconds=900.0),
                knowledge_index=_knowledge_index_for(args.configuration),
            )
        elif args.provider == "lovable":
            # Fast (seconds a trial, no GPU), but each trial's evidence leaves the machine for
            # Lovable and Google, and each call spends Lovable AI credits. The shared token is read
            # when the first call is made, so a missing one stops the run before any trial is
            # recorded (ProviderConfigError is not an httpx error, so it is not swallowed as one).
            from incidentgpt.reasoning.engine import ReasoningEngine
            from incidentgpt.reasoning.provider import OpenAICompatibleProvider

            reasoning_engine = ReasoningEngine(
                OpenAICompatibleProvider(model=args.lovable_model),
                knowledge_index=_knowledge_index_for(args.configuration),
            )

        output_dir = args.replay_dir / args.configuration
        try:
            records = replay_runner.replay_all(
                args.trials_dir, args.snapshots_dir, args.configuration,
                reasoning_engine=reasoning_engine, output_dir=output_dir,
            )
        except replay_runner.ProviderMismatch as error:
            raise SystemExit(f"refusing to continue: {error}")
        for record in records:
            if record["excluded"]:
                print(f"{record['trial_id']}: EXCLUDED ({record['excluded_reason']})")
            else:
                print(
                    f"{record['trial_id']}: {record['scoring']['outcome']} "
                    f"(predicted={record['scoring'].get('predicted_category')})"
                )
        included = sum(1 for r in records if not r["excluded"])
        print(f"replayed {len(records)} trial(s) against '{args.configuration}', "
              f"{included} scored, {len(records) - included} excluded")
        return 0

    if args.command == "tune":
        grid = threshold_grid(args.lowest, args.highest, args.step)
        path, rows, margin = reports_threshold.write_threshold_report(
            args.trials_dir, args.reports_dir, grid
        )
        print(f"wrote {path}")
        print("threshold  injected-pass  wrong  abstained  false-positives  unknown-abstained")
        for row in rows:
            print(
                f"  {row.threshold:.2f}      {row.injected_pass:>3}/{row.injected_total:<3}"
                f"      {row.injected_wrong:>3}    {row.injected_abstained:>3}"
                f"        {row.false_positives:>3}/{row.controls_total:<3}"
                f"          {row.unknown_abstained}/{row.unknown_total}"
            )
        interval = margin.interval
        print(
            "threshold interval that keeps every correctly ranked fault and every control right: "
            + (f"({interval[0]:.4f}, {interval[1]:.4f}]" if interval else "none")
        )
        return 0

    if args.command == "compare":
        path, comparison = reports_compare.write_comparison(
            args.trials_dir, args.replay_dir, args.reports_dir,
        )
        print(f"wrote {path}")
        for name, bucket in sorted(comparison.items()):
            if "pass_rate" in bucket:
                print(
                    f"  {name:24} {bucket['passed']}/{bucket['trials']} "
                    f"({bucket['pass_rate']:.3f}, 95% CI {bucket['wilson_lower']:.3f}-{bucket['wilson_upper']:.3f})"
                )
            else:
                print(f"  {name:24} not run: {'; '.join(bucket.get('excluded_reasons') or [])}")
        return 0

    if args.command == "report":
        path, summary = write_report(args.trials_dir, args.reports_dir)
        print(f"wrote {path}")
        print(f"total trials: {summary['total_trials']}")
        if summary["fault_trials"]:
            fault = summary["fault_trials"]
            print(
                f"injected faults: {fault['passed']}/{fault['trials']} "
                f"({fault['pass_rate']:.3f}, 95% CI {fault['wilson_lower']:.3f}-{fault['wilson_upper']:.3f})"
            )
        if summary["negative_controls"]:
            control = summary["negative_controls"]
            print(
                f"negative controls: {control['passed']}/{control['trials']} passed, "
                f"{summary['false_positives']} false positive(s)"
            )
        return 0

    selected_ids = expand_experiments(args.experiments)
    unknown = [name for name in selected_ids if name not in EXPERIMENTS]
    if unknown:
        raise SystemExit(f"unknown experiment(s): {', '.join(unknown)}")

    if args.target_per_experiment is not None:
        selected_ids, version, counts = pending_experiments(
            selected_ids, args.trials_dir, args.target_per_experiment, args.pipeline_version
        )
        print(f"resuming against pipeline version {version or '(none recorded)'}")
        for experiment_id, have in sorted(counts.items()):
            print(f"  {experiment_id:34} {have}/{args.target_per_experiment}")
        if not selected_ids:
            print("nothing to run: every experiment already has enough good trials")
            return 0
        experiments = [EXPERIMENTS[name] for name in selected_ids]
    else:
        experiments = [EXPERIMENTS[name] for name in selected_ids] * args.repeat
    if not args.database_url:
        raise SystemExit(
            "DATABASE_URL is not set: pass --database-url or set $DATABASE_URL (through a Postgres port-forward). "
            "The value is in the cluster Secret incidentgpt-core-secrets (docs/running-locally.md)."
        )
    harness = LiveHarness(
        HarnessConfig(
            database_url=args.database_url,
            core_url=args.core_url,
            trials_dir=args.trials_dir,
        )
    )
    start_index = (
        args.start_index
        if args.start_index is not None
        else next_trial_index(args.trials_dir)
    )
    records = harness.run_suite(experiments, start_index=start_index)
    for record in records:
        print(
            f"{record['trial_id']} {record['experiment']['experiment_id']}: "
            f"{record['scoring']['outcome']} "
            f"(predicted={record['scoring'].get('predicted_category')})"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
