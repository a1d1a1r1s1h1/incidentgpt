"""Ablation comparison across pipeline configurations.

Reads live trial records (grouped by whatever `pipeline.configuration`
they actually ran under -- "rules_only" for every trial live mode has
produced so far, since that is the only configuration live mode runs)
alongside every replay configuration's records, buckets each
configuration's included trials with the exact same
`reports.generate.bucket_outcomes` the single-configuration report
already uses, and lays them out side by side. This is the design
spec's comparison table, not a new metric: rules-only, LLM-only,
LLM+RAG, rules+LLM, full IncidentGPT, and (once Phase 14 exists) ML+LLM.
"""
from __future__ import annotations

import json
import pathlib
from typing import Any

from evaluation.replay.configurations import CONFIGURATIONS
from evaluation.reports.generate import bucket_outcomes, correlation_version, latest_version


def load_records(directory: pathlib.Path, pattern: str) -> list[dict[str, Any]]:
    directory = pathlib.Path(directory)
    if not directory.exists():
        return []
    return [
        json.loads(path.read_text(encoding="utf-8")) for path in sorted(directory.glob(pattern))
    ]


def compare(live_trials_dir: pathlib.Path, replay_root: pathlib.Path) -> dict[str, Any]:
    """One bucket per pipeline configuration, live and replayed side by
    side. A configuration whose every trial was excluded (typically:
    no LLM provider supplied) still gets a row, stating why it has no
    score -- a missing row would be indistinguishable from "nobody has
    tried this yet" when the real reason is "cannot run without
    credentials"."""
    buckets: dict[str, dict[str, Any]] = {}

    by_live_configuration: dict[str, list[dict[str, Any]]] = {}
    for record in load_records(live_trials_dir, "TRIAL-*.json"):
        configuration = record.get("pipeline", {}).get("configuration") or "unknown"
        by_live_configuration.setdefault(configuration, []).append(record)

    for configuration, records in by_live_configuration.items():
        included = [r for r in records if not r.get("excluded")]
        if not included:
            continue
        # Only the newest correlation_version present is pooled -- the
        # same discipline reports.generate.summarize() already applies.
        # Averaging trials from before and after a rule change into one
        # figure would describe no pipeline that ever actually ran.
        current = latest_version(included)
        current_only = [r for r in included if correlation_version(r) == current]
        buckets[configuration] = {
            "source": "live",
            "correlation_version": current,
            **bucket_outcomes(current_only),
        }

    for configuration in CONFIGURATIONS:
        records = load_records(pathlib.Path(replay_root) / configuration, "REPLAY-*.json")
        included = [r for r in records if not r.get("excluded")]
        excluded = [r for r in records if r.get("excluded")]
        key = f"{configuration} (replay)"
        if included:
            buckets[key] = {"source": "replay", **bucket_outcomes(included)}
        elif records:
            reasons = sorted(
                {str(r["excluded_reason"]) for r in excluded if r.get("excluded_reason")}
            )
            buckets[key] = {
                "source": "replay",
                "trials": 0,
                "excluded_trials": len(excluded),
                "excluded_reasons": reasons,
            }

    return buckets


def render_markdown(comparison: dict[str, Any]) -> str:
    lines = [
        "# Pipeline configuration comparison",
        "",
        "Every configuration is scored against the same ground truth via "
        "`scoring.trial.score_trial` -- no configuration is scored by a "
        "different rule.",
        "",
        "| Configuration | Source | Version | Trials | Pass rate | 95% Wilson interval |",
        "|---|---|---|---|---|---|",
    ]
    for name, bucket in sorted(comparison.items()):
        version = bucket.get("correlation_version") or "-"
        if "pass_rate" in bucket:
            lines.append(
                f"| {name} | {bucket['source']} | {version} | {bucket['trials']} | "
                f"{bucket['pass_rate']:.1%} | "
                f"[{bucket['wilson_lower']:.3f}, {bucket['wilson_upper']:.3f}] |"
            )
        else:
            reasons = "; ".join(bucket.get("excluded_reasons") or []) or "no trials recorded"
            lines.append(f"| {name} | {bucket['source']} | {version} | 0 | -- | not run: {reasons} |")
    lines.append("")
    return "\n".join(lines)


def write_comparison(
    live_trials_dir: pathlib.Path, replay_root: pathlib.Path, reports_dir: pathlib.Path
) -> tuple[pathlib.Path, dict[str, Any]]:
    comparison = compare(live_trials_dir, replay_root)
    reports_dir = pathlib.Path(reports_dir)
    reports_dir.mkdir(parents=True, exist_ok=True)
    md_path = reports_dir / "pipeline-comparison.md"
    json_path = reports_dir / "pipeline-comparison.json"
    md_path.write_text(render_markdown(comparison), encoding="utf-8")
    json_path.write_text(json.dumps(comparison, indent=2, sort_keys=True), encoding="utf-8")
    return md_path, comparison
