"""Report generation for the zero-AI milestone.

Reports RCA accuracy with a Wilson interval, and keeps abstentions in
their own column rather than folding them into failures -- a system
that declines under weak evidence and a system that names the wrong
cause are different results, and the negative controls exist precisely
to measure the difference.

Provenance (correlation version, abstention threshold, snapshot ids) is
carried into the report so a number can be traced back to the rules and
the frozen evidence that produced it.
"""
from __future__ import annotations

import json
import pathlib
from typing import Any

from evaluation.scoring import trial as trial_scoring
from evaluation.scoring.metrics import summarize_proportion


def load_trials(trials_dir: pathlib.Path) -> list[dict[str, Any]]:
    return [
        json.loads(path.read_text(encoding="utf-8"))
        for path in sorted(trials_dir.glob("TRIAL-*.json"))
    ]


def bucket_outcomes(records: list[dict[str, Any]]) -> dict[str, Any]:
    outcomes = [record["scoring"]["outcome"] for record in records]
    passes = sum(1 for outcome in outcomes if outcome == trial_scoring.PASS)
    summary = summarize_proportion(passes, len(records))
    return {
        "trials": len(records),
        "passed": passes,
        "failed": sum(1 for outcome in outcomes if outcome == trial_scoring.FAIL),
        "abstained": sum(1 for outcome in outcomes if outcome == trial_scoring.ABSTAINED),
        # Counted and shown separately: a fault nobody detected never
        # reached the correlation engine, so folding it in with either
        # the failures or the abstentions would attribute a detection
        # outcome to the diagnosis stage.
        "not_detected": sum(
            1 for outcome in outcomes if outcome == trial_scoring.NO_DETECTION
        ),
        "pass_rate": summary.proportion,
        "wilson_lower": summary.lower,
        "wilson_upper": summary.upper,
        "confidence": summary.confidence,
    }


def partition(records: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Excluded trials are kept and reported, never quietly dropped.

    A trial excluded for a stated methodological reason is evidence
    about the method; deleting it would hide the reason it was run
    wrong in the first place."""
    included = [r for r in records if not r.get("excluded")]
    excluded = [r for r in records if r.get("excluded")]
    return included, excluded


def is_unknown_fault(record: dict[str, Any]) -> bool:
    return record["ground_truth"].get("taxonomy_status") == "unknown_to_rules"


def correlation_version(record: dict[str, Any]) -> str:
    return record["pipeline"].get("correlation_version") or "unknown"


def latest_version(records: list[dict[str, Any]]) -> str | None:
    versions = {correlation_version(record) for record in records}
    versions.discard("unknown")
    return max(versions) if versions else None


def summarize(records: list[dict[str, Any]]) -> dict[str, Any]:
    records, excluded = partition(records)

    # Only trials sharing a rule version are pooled. Correlation
    # changed materially during Phase 11 -- three categories added,
    # weights rebalanced, a signal's inputs corrected -- and averaging
    # results from before and after into one accuracy figure describes
    # no system that ever existed. Older trials stay in the record,
    # reported under their own version.
    current = latest_version(records)
    superseded = [
        record
        for record in records
        if current is not None and correlation_version(record) != current
    ]
    records = [
        record
        for record in records
        if current is None or correlation_version(record) == current
    ]
    injected = [r for r in records if r["ground_truth"]["category"] is not None]
    # The unknown-fault trial is reported on its own and never averaged
    # into the headline number. It is a single held-out fault outside
    # the taxonomy, run to see what the system does with a class it was
    # never given a rule for -- not a sample from the same population.
    # Averaging it into known-class accuracy would move that figure
    # while telling you nothing, and would dress up one observation as
    # evidence of zero-shot generalization.
    fault_trials = [r for r in injected if not is_unknown_fault(r)]
    unknown_trials = [r for r in injected if is_unknown_fault(r)]
    control_trials = [r for r in records if r["ground_truth"]["category"] is None]

    by_experiment: dict[str, Any] = {}
    for record in records:
        by_experiment.setdefault(record["experiment"]["experiment_id"], []).append(record)

    versions = {
        record["pipeline"].get("correlation_version")
        for record in records
        if record["pipeline"].get("correlation_version")
    }
    thresholds = {
        record["pipeline"].get("abstain_threshold")
        for record in records
        if record["pipeline"].get("abstain_threshold") is not None
    }

    return {
        "correlation_version": current,
        "total_trials": len(records),
        "superseded_trials": [
            {
                "trial_id": record["trial_id"],
                "experiment_id": record["experiment"]["experiment_id"],
                "correlation_version": correlation_version(record),
                "outcome": record["scoring"]["outcome"],
            }
            for record in superseded
        ],
        "excluded_trials": [
            {
                "trial_id": record["trial_id"],
                "experiment_id": record["experiment"]["experiment_id"],
                "reason": record.get("excluded_reason"),
            }
            for record in excluded
        ],
        "fault_trials": bucket_outcomes(fault_trials) if fault_trials else None,
        "unknown_fault_trials": [
            {
                "trial_id": record["trial_id"],
                "experiment_id": record["experiment"]["experiment_id"],
                "ground_truth": record["ground_truth"]["category"],
                "predicted": record["scoring"].get("predicted_category"),
                "outcome": record["scoring"]["outcome"],
            }
            for record in unknown_trials
        ],
        "negative_controls": bucket_outcomes(control_trials) if control_trials else None,
        "false_positives": sum(
            1 for record in control_trials if record["scoring"].get("false_positive")
        ),
        "by_experiment": {
            experiment_id: bucket_outcomes(items) for experiment_id, items in sorted(by_experiment.items())
        },
        "correlation_versions": sorted(versions),
        "abstain_thresholds": sorted(thresholds),
    }


def _format_bucket(name: str, bucket: dict[str, Any] | None) -> str:
    if not bucket:
        return f"| {name} | 0 | - | - | - | - | - |"
    return (
        f"| {name} | {bucket['trials']} | {bucket['passed']} | {bucket['abstained']} | "
        f"{bucket['not_detected']} | "
        f"{bucket['pass_rate']:.3f} | {bucket['wilson_lower']:.3f} - {bucket['wilson_upper']:.3f} |"
    )


def render_markdown(records: list[dict[str, Any]], summary: dict[str, Any]) -> str:
    records, _excluded = partition(records)
    current = summary.get("correlation_version")
    if current is not None:
        records = [r for r in records if correlation_version(r) == current]
    lines = [
        "# IncidentGPT evaluation - RCA accuracy (rules only, no AI)",
        "",
        "Pipeline configuration: `rules_only`. No LLM and no retrieval are",
        "involved in these numbers; this is the deterministic correlation",
        "pipeline measured on its own, before any AI component is added as",
        "an experimental treatment.",
        "",
        f"- Correlation version: {summary.get('correlation_version') or 'n/a'}",
        f"- Abstention threshold(s): {', '.join(str(t) for t in summary['abstain_thresholds']) or 'n/a'}",
        f"- Total trials: {summary['total_trials']}",
        "",
        "## Results",
        "",
        "| Group | Trials | Passed | Abstained | Not detected | Pass rate | 95% Wilson interval |",
        "|---|---|---|---|---|---|---|",
        _format_bucket("Injected faults (known classes)", summary["fault_trials"]),
        _format_bucket("Negative controls", summary["negative_controls"]),
        "",
        f"False positives on negative controls: **{summary['false_positives']}**",
        "",
        "The unknown-fault trial is deliberately absent from the table above",
        "and reported separately below. It is one held-out fault from outside",
        "the taxonomy, not a sample from the same population, so averaging it",
        "into the accuracy figure would move that number without informing it.",
        "",
        "Intervals are Wilson score intervals. At these trial counts the",
        "normal approximation would run outside [0, 1] and collapse to zero",
        "width at a perfect or zero pass rate, claiming a certainty the",
        "sample size does not support.",
        "",
        "## By experiment",
        "",
        "| Experiment | Trials | Passed | Abstained | Not detected | Pass rate | 95% Wilson interval |",
        "|---|---|---|---|---|---|---|",
    ]
    for experiment_id, bucket in summary["by_experiment"].items():
        lines.append(_format_bucket(experiment_id, bucket))

    lines += [
        "",
        "## Trials",
        "",
        "| Trial | Experiment | Ground truth | Predicted | Score | Outcome | Snapshot |",
        "|---|---|---|---|---|---|---|",
    ]
    for record in records:
        correlation = record.get("correlation_result") or {}
        scoring = record["scoring"]
        lines.append(
            f"| {record['trial_id']} "
            f"| {record['experiment']['experiment_id']} "
            f"| {record['ground_truth']['category'] or '(none)'} "
            f"| {scoring.get('predicted_category') or '(abstained)'} "
            f"| {correlation.get('top_score', '-')} "
            f"| {scoring['outcome']} "
            f"| {record.get('evidence_snapshot_id') or '-'} |"
        )

    if summary["superseded_trials"]:
        lines += [
            "",
            "## Superseded trials",
            "",
            "Run against an earlier version of the correlation rules and",
            "therefore not pooled with the numbers above. They are kept because",
            "they are real results -- just results about a different system.",
            "Averaging accuracy from before and after a rule change would",
            "describe no system that ever existed.",
            "",
            "| Trial | Experiment | Correlation version | Outcome |",
            "|---|---|---|---|",
        ]
        for item in summary["superseded_trials"]:
            lines.append(
                f"| {item['trial_id']} | {item['experiment_id']} "
                f"| {item['correlation_version']} | {item['outcome']} |"
            )

    if summary["unknown_fault_trials"]:
        lines += [
            "",
            "## Unknown-fault trial",
            "",
            "A failure class the rules cannot express, run to see what the",
            "system does when the right answer is not in its vocabulary. For",
            "the rules-only configuration there are only two defensible",
            "outcomes: abstain, or name a taxonomy category and be wrong.",
            "Naming the wrong cause here is a recorded result, not a defect in",
            "the trial -- it is the measurement this trial exists to take, and",
            "it is the baseline the LLM's `propose_new` path has to beat.",
            "",
            "| Trial | Experiment | Ground truth | Predicted | Outcome |",
            "|---|---|---|---|---|",
        ]
        for item in summary["unknown_fault_trials"]:
            lines.append(
                f"| {item['trial_id']} | {item['experiment_id']} "
                f"| {item['ground_truth']} "
                f"| {item['predicted'] or '(abstained)'} | {item['outcome']} |"
            )

    if summary["excluded_trials"]:
        lines += [
            "",
            "## Excluded trials",
            "",
            "Recorded but not counted, with the reason stated. They are kept",
            "because a trial excluded for a methodological reason is evidence",
            "about the method.",
            "",
            "| Trial | Experiment | Reason |",
            "|---|---|---|",
        ]
        for item in summary["excluded_trials"]:
            lines.append(
                f"| {item['trial_id']} | {item['experiment_id']} | {item['reason']} |"
            )

    lines += [
        "",
        "## Limitations",
        "",
        "Negative controls ran on both `inventory` (never faulted) and",
        "`payment` (the fault target). The payment control is the harder of",
        "the two: its tight 64Mi limit leaves baseline memory ratio around",
        "0.81, which is precisely the shape a memory-exhaustion false",
        "positive would take. With a verified-clean evidence window it",
        "scored 0.109 -- partial memory_pressure activation and nothing",
        "else -- and abstained.",
        "",
        "The operational cost of that control is worth noting: payment",
        "OOM-kills on its own between trials, so clean windows for it are",
        "scarce and two earlier attempts were auto-excluded for contaminated",
        "evidence (listed above). A workload tuned to fail readily under",
        "injection is an awkward negative-control target even when it is a",
        "valid one.",
        "",
        "Trials are spaced rather than run back to back. Every headline",
        "feature is a delta against the ten minutes before detection, so a",
        "trial started while the previous injection is still inside that",
        "window measures the previous fault as its own baseline. That is not",
        "a weakened measurement but an inverted one: two latency trials run",
        "this way reported p99 baselines of 2465ms and 1404ms against a",
        "~1020ms incident p99, so 500ms of actively injected delay registered",
        "as an improvement. The harness now waits for the previous trial's",
        "fault to leave the lookback, which is why trial throughput is bounded",
        "by the lookback window rather than by fault duration.",
        "",
        "Detection latency differs by failure class and is not comparable",
        "across them. Memory exhaustion is reported by the kernel and reaches",
        "the Watcher immediately; latency, dependency and DNS faults are only",
        "visible through metric-based alerts that average over two minutes and",
        "then hold for thirty seconds. Time-to-detection figures should be",
        "read per class, never pooled.",
        "",
        "Two environmental failure modes are worth stating, because both were",
        "initially indistinguishable from the system under test failing, and",
        "both fail in that direction. A fault can only reach pods on a node",
        "running a chaos-daemon: the DNS experiment reported Selected=True",
        "while failing to inject, because CoreDNS runs on the control-plane",
        "and the daemon did not. And the evaluation host must stay awake for",
        "the length of a trial -- one suspend produced a 27-minute gap in",
        "which nothing was scraped and no alert could evaluate, which the",
        "harness recorded as a fault that went undetected. Trials now verify",
        "injection and check their own wall clock, and either condition",
        "excludes a trial rather than scoring it.",
        "",
        "Ground truth here is synthetic: faults are injected by Chaos Mesh",
        "into a single-host kind cluster. These results characterise the",
        "evaluated incident classes under controlled conditions and do not",
        "establish equivalent accuracy on arbitrary production incidents.",
        "",
    ]
    return "\n".join(lines)


def write_report(
    trials_dir: pathlib.Path, reports_dir: pathlib.Path
) -> tuple[pathlib.Path, dict[str, Any]]:
    records = load_trials(trials_dir)
    summary = summarize(records)

    reports_dir.mkdir(parents=True, exist_ok=True)
    (reports_dir / "rca-accuracy.json").write_text(
        json.dumps({"summary": summary, "trials": records}, indent=2), encoding="utf-8"
    )
    markdown_path = reports_dir / "rca-accuracy.md"
    markdown_path.write_text(render_markdown(records, summary), encoding="utf-8")
    return markdown_path, summary
