"""Offline replay mode: runs a pipeline configuration against a frozen
Evidence Snapshot and scores it against the same ground truth its live
trial recorded -- no cluster, no fault injection, no waiting.

A replay record deliberately mirrors the live trial record's shape
(`ground_truth`, `pipeline`, `correlation_result`, `scoring`,
`excluded`/`excluded_reason`) rather than inventing a parallel one:
`reports/compare.py` and every existing report helper in
`scoring/` already know how to read that shape, and a second shape
would just be a second thing to keep in sync with the first.
"""
from __future__ import annotations

import datetime
import json
import pathlib
from typing import Any

import httpx

from evaluation.replay import configurations, loader
from evaluation.scoring import trial as trial_scoring


def replay_trial(
    trial_record: dict[str, Any],
    snapshots_dir: pathlib.Path,
    configuration: str,
    *,
    reasoning_engine: Any | None = None,
) -> dict[str, Any]:
    """Raises FileNotFoundError (propagated from the loader, or raised
    directly when the trial never had a snapshot at all -- an
    abstained live trial has no prediction_incident, so the harness
    never called the snapshot endpoint for it) if the trial cannot be
    replayed. The caller decides whether that is fatal for a whole run
    or just this one trial."""
    snapshot_id = trial_record["evidence_snapshot_id"]
    if not snapshot_id:
        raise FileNotFoundError(
            f"{trial_record['trial_id']} has no evidence_snapshot_id -- its live run "
            "never converged on a prediction_incident to freeze"
        )
    snapshot = loader.load_snapshot(loader.snapshot_path(snapshots_dir, snapshot_id))

    outcome = configurations.run(
        configuration, snapshot.scope, snapshot.evidence_summary, reasoning_engine=reasoning_engine
    )

    ground_truth = trial_record["ground_truth"]
    scored = (
        None
        if outcome["not_run"]
        else trial_scoring.score_trial(
            ground_truth["category"],
            tuple(ground_truth.get("acceptable_labels") or ()),
            outcome["correlation_result"],
            # A replayed snapshot was, by construction, a real opened
            # incident -- there is nothing left in a frozen snapshot to
            # ask "was this even detected", so NO_DETECTION (a live-mode
            # concept) cannot occur here.
            incidents_opened=1,
        )
    )

    return {
        "trial_id": f"REPLAY-{trial_record['trial_id']}-{configuration}",
        "replayed_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "replay_of": {
            "trial_id": trial_record["trial_id"],
            "evidence_snapshot_id": snapshot_id,
            "original_configuration": trial_record.get("pipeline", {}).get("configuration"),
        },
        "ground_truth": ground_truth,
        "pipeline": {
            "configuration": configuration,
            "correlation_version": outcome["correlation_result"].get("correlation_version")
            or trial_record.get("pipeline", {}).get("correlation_version"),
        },
        "correlation_result": outcome["correlation_result"],
        "diagnosis": outcome.get("diagnosis"),
        "excluded": outcome["not_run"],
        "excluded_reason": outcome.get("reason"),
        "scoring": scored,
    }


def load_local_trials(trials_dir: pathlib.Path) -> list[dict[str, Any]]:
    return [
        json.loads(path.read_text(encoding="utf-8"))
        for path in sorted(pathlib.Path(trials_dir).glob("TRIAL-*.json"))
    ]


def _excluded_record(
    trial_record: dict[str, Any], configuration: str, reason: str
) -> dict[str, Any]:
    return {
        "trial_id": f"REPLAY-{trial_record['trial_id']}-{configuration}",
        "replayed_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "replay_of": {
            "trial_id": trial_record["trial_id"],
            "evidence_snapshot_id": trial_record.get("evidence_snapshot_id"),
            "original_configuration": trial_record.get("pipeline", {}).get("configuration"),
        },
        "ground_truth": trial_record["ground_truth"],
        "pipeline": {"configuration": configuration},
        "correlation_result": None,
        "diagnosis": None,
        "excluded": True,
        "excluded_reason": reason,
        "scoring": None,
    }


def replay_all(
    trials_dir: pathlib.Path,
    snapshots_dir: pathlib.Path,
    configuration: str,
    *,
    reasoning_engine: Any | None = None,
    output_dir: pathlib.Path | None = None,
) -> list[dict[str, Any]]:
    """Replays every locally recorded trial. A trial whose snapshot is
    missing locally, or whose LLM provider request fails outright (a
    real risk across a multi-hour run against a local model), is
    recorded as excluded rather than aborting the whole run -- one bad
    trial must not cost every other trial's already-computed result.

    When `output_dir` is given, each record is written the moment it is
    computed rather than held in memory until the whole batch returns,
    and a trial whose record already exists there is loaded instead of
    re-run. Against a local model, a single configuration's full batch
    can run for hours; without this, anything that kills the process
    partway through -- a driver hiccup, the host app restarting --
    discards every trial already paid for in GPU time, not just the one
    in flight."""
    records = []
    for trial_record in load_local_trials(trials_dir):
        existing = _load_existing_record(output_dir, trial_record["trial_id"], configuration)
        if existing is not None:
            records.append(existing)
            continue

        try:
            record = replay_trial(
                trial_record, snapshots_dir, configuration, reasoning_engine=reasoning_engine
            )
        except FileNotFoundError as error:
            record = _excluded_record(trial_record, configuration, str(error))
        except httpx.HTTPError as error:
            record = _excluded_record(
                trial_record, configuration, f"LLM provider request failed: {error}"
            )

        if output_dir is not None:
            write_replay_record(record, output_dir)
        records.append(record)
    return records


def _load_existing_record(
    output_dir: pathlib.Path | None, trial_id: str, configuration: str
) -> dict[str, Any] | None:
    if output_dir is None:
        return None
    path = pathlib.Path(output_dir) / f"REPLAY-{trial_id}-{configuration}.json"
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def write_replay_record(record: dict[str, Any], output_dir: pathlib.Path) -> pathlib.Path:
    output_dir = pathlib.Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    path = output_dir / f"{record['trial_id']}.json"
    path.write_text(json.dumps(record, indent=2, sort_keys=True), encoding="utf-8")
    return path
