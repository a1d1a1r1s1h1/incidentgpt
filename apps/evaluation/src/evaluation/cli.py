"""Evaluation harness entry point.

Runs against a live cluster, so it needs a reachable Postgres and
IncidentGPT Core. Both are normally port-forwarded:

    kubectl -n incidentgpt port-forward svc/postgres 15432:5432
    kubectl -n incidentgpt port-forward svc/incidentgpt-core 18000:8000
"""
from __future__ import annotations

import argparse
import logging
import os
import pathlib

from evaluation.experiments.catalog import EXPERIMENTS
from evaluation.reports.generate import write_report
from evaluation.runner import HarnessConfig, LiveHarness

DEFAULT_DATABASE_URL = "postgresql://incidentgpt:incidentgpt-dev-password@localhost:15432/incidentgpt"
DEFAULT_CORE_URL = "http://localhost:18000"
PACKAGE_ROOT = pathlib.Path(__file__).resolve().parents[2]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="evaluation")
    parser.add_argument(
        "--database-url", default=os.environ.get("DATABASE_URL", DEFAULT_DATABASE_URL)
    )
    parser.add_argument("--core-url", default=os.environ.get("CORE_URL", DEFAULT_CORE_URL))
    parser.add_argument("--trials-dir", type=pathlib.Path, default=PACKAGE_ROOT / "trials")
    parser.add_argument("--reports-dir", type=pathlib.Path, default=PACKAGE_ROOT / "reports_out")

    subparsers = parser.add_subparsers(dest="command", required=True)

    run = subparsers.add_parser("run", help="run trials against the live cluster")
    run.add_argument("experiments", nargs="+", help="experiment ids, or 'all'")
    run.add_argument("--repeat", type=int, default=1)
    run.add_argument("--start-index", type=int, default=1)

    subparsers.add_parser("report", help="summarize recorded trials")
    subparsers.add_parser("list", help="list available experiments")
    return parser


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    args = build_parser().parse_args(argv)

    if args.command == "list":
        for experiment_id, experiment in sorted(EXPERIMENTS.items()):
            print(f"{experiment_id}: {experiment.description}")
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

    selected_ids = list(EXPERIMENTS) if args.experiments == ["all"] else args.experiments
    unknown = [name for name in selected_ids if name not in EXPERIMENTS]
    if unknown:
        raise SystemExit(f"unknown experiment(s): {', '.join(unknown)}")

    experiments = [EXPERIMENTS[name] for name in selected_ids] * args.repeat
    harness = LiveHarness(
        HarnessConfig(
            database_url=args.database_url,
            core_url=args.core_url,
            trials_dir=args.trials_dir,
        )
    )
    records = harness.run_suite(experiments, start_index=args.start_index)
    for record in records:
        print(
            f"{record['trial_id']} {record['experiment']['experiment_id']}: "
            f"{record['scoring']['outcome']} "
            f"(predicted={record['scoring'].get('predicted_category')})"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
