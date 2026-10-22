"""Offline sweep of the abstention threshold over the stored trials (Task 19).

The correlation rules are deterministic, so what a different threshold would have done to a recorded
trial can be recomputed from the evidence summary frozen in its trial file: no cluster, no fault, no
model. Each trial is re-run through the live `correlation.engine.correlate` with the threshold set to
each grid value, and scored with the project's own `score_trial`, so a pass, a wrong cause, an
abstention and a false positive mean here what they mean everywhere else.

What this is, and is not:

- It is the tuning experiment that precedes the freeze: it shows the range of thresholds that keep
  every correctly ranked fault diagnosed (an upper bound) and keep every negative control abstained
  (a lower bound), and how wide the margin is.
- It is **development-set** evidence. Every stored trial is re-run with the *current* rules, whatever
  version first scored it, and those rules were developed against these failures. It does not freeze
  anything: the freeze is a recorded decision with the sponsor's approval, taken before any held-out
  trial runs.
"""
from __future__ import annotations

import pathlib
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

import incidentgpt.correlation.engine as correlation_engine

from evaluation.reports.generate import is_unknown_fault, load_trials, partition
from evaluation.scoring import trial as trial_scoring

DEFAULT_GRID: tuple[float, ...] = tuple(round(0.20 + 0.05 * step, 2) for step in range(9))  # 0.20 .. 0.60

INJECTED = "injected_fault"
CONTROL = "negative_control"
UNKNOWN = "unknown_fault"


@contextmanager
def abstain_threshold(value: float) -> Iterator[None]:
    """Sets the engine's threshold for the duration of a block. `correlate` reads it at call time."""
    original = correlation_engine.ABSTAIN_THRESHOLD
    correlation_engine.ABSTAIN_THRESHOLD = value
    try:
        yield
    finally:
        correlation_engine.ABSTAIN_THRESHOLD = original


def kind_of(record: dict[str, Any]) -> str:
    truth = record.get("ground_truth") or {}
    if truth.get("category") is None:
        return CONTROL
    return UNKNOWN if is_unknown_fault(record) else INJECTED


def usable(records: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Counted trials that reached the correlation engine and kept their evidence.

    An excluded trial is left out (as `evaluation report` leaves it out). A trial that opened no
    incident was never put to the engine, so there is nothing to re-run.
    """
    included, _excluded = partition(list(records))
    return [
        record
        for record in included
        if record.get("evidence_summary") and (record.get("incidents_opened") or 0) >= 1
    ]


def rescore(record: dict[str, Any], threshold: float) -> dict[str, Any]:
    """One trial re-run at `threshold`: the engine's result and its score."""
    with abstain_threshold(threshold):
        result = correlation_engine.correlate(record["evidence_summary"])
    truth = record.get("ground_truth") or {}
    score = trial_scoring.score_trial(
        truth.get("category"),
        truth.get("acceptable_labels") or (),
        result,
        record.get("incidents_opened"),
    )
    return {"result": result, "score": score}


@dataclass
class Row:
    threshold: float
    injected_total: int = 0
    injected_pass: int = 0
    injected_wrong: int = 0
    injected_abstained: int = 0
    controls_total: int = 0
    false_positives: int = 0
    unknown_total: int = 0
    unknown_abstained: int = 0
    unknown_named: int = 0


def sweep(records: Sequence[dict[str, Any]], grid: Sequence[float] = DEFAULT_GRID) -> list[Row]:
    trials = usable(records)
    rows = []
    for threshold in grid:
        row = Row(threshold=threshold)
        for record in trials:
            outcome = rescore(record, threshold)["score"]
            kind = kind_of(record)
            if kind == INJECTED:
                row.injected_total += 1
                if outcome["outcome"] == trial_scoring.PASS:
                    row.injected_pass += 1
                elif outcome["outcome"] == trial_scoring.ABSTAINED:
                    row.injected_abstained += 1
                else:
                    row.injected_wrong += 1
            elif kind == CONTROL:
                row.controls_total += 1
                row.false_positives += int(outcome["false_positive"])
            else:
                row.unknown_total += 1
                if outcome["abstained"]:
                    row.unknown_abstained += 1
                else:
                    row.unknown_named += 1
        rows.append(row)
    return rows


@dataclass
class Margin:
    """Where the scores sit, independent of any threshold.

    `lowest_correct` is the lowest top score among injected faults the rules rank correctly: a
    threshold above it would turn that trial into an abstention. `highest_control` is the highest top
    score among negative controls: a threshold at or below it makes that control a false positive.
    A threshold in (`highest_control`, `lowest_correct`] keeps every ranked-correct fault diagnosed and
    every control quiet; the wider that interval, the less the choice matters.
    """

    lowest_correct: float | None
    lowest_correct_trial: str | None
    highest_control: float | None
    highest_control_trial: str | None
    highest_wrong: float | None
    highest_unknown: float | None

    @property
    def interval(self) -> tuple[float, float] | None:
        if self.lowest_correct is None or self.highest_control is None:
            return None
        if self.highest_control >= self.lowest_correct:
            return None
        return (self.highest_control, self.lowest_correct)


def margins(records: Sequence[dict[str, Any]]) -> Margin:
    correct: list[tuple[float, str]] = []
    controls: list[tuple[float, str]] = []
    wrong: list[float] = []
    unknown: list[float] = []
    for record in usable(records):
        # Threshold 0: nothing abstains, so what is left is how the rules rank and how high they score.
        outcome = rescore(record, 0.0)
        top = float(outcome["result"].get("top_score") or 0.0)
        trial_id = str(record.get("trial_id", "?"))
        kind = kind_of(record)
        if kind == INJECTED:
            if outcome["score"]["outcome"] == trial_scoring.PASS:
                correct.append((top, trial_id))
            else:
                wrong.append(top)
        elif kind == CONTROL:
            controls.append((top, trial_id))
        else:
            unknown.append(top)
    lowest = min(correct, default=None)
    highest = max(controls, default=None)
    return Margin(
        lowest_correct=lowest[0] if lowest else None,
        lowest_correct_trial=lowest[1] if lowest else None,
        highest_control=highest[0] if highest else None,
        highest_control_trial=highest[1] if highest else None,
        highest_wrong=max(wrong, default=None),
        highest_unknown=max(unknown, default=None),
    )


def render(rows: Sequence[Row], margin: Margin, trial_count: int, version: str) -> str:
    def fmt(value: float | None) -> str:
        return "-" if value is None else f"{value:.4f}"

    lines = [
        "# Abstention threshold sweep (development set)",
        "",
        f"{trial_count} counted trials that reached the correlation engine, each re-run offline through "
        f"`correlation.engine.correlate` (rules version {version}) at every threshold below and scored "
        "with `score_trial`. Excluded trials and trials that opened no incident are left out.",
        "",
        "**Development-set evidence, not a freeze.** The stored trials were run under rule versions 1.0 to "
        f"1.2 and are all re-run here with {version}, which was developed against them. The threshold "
        "is frozen only by a recorded decision with the sponsor's approval, before any held-out trial.",
        "",
        "| threshold | injected: pass | wrong cause | abstained | controls: false positives | unknown fault: abstained | named a cause |",
        "|---|---|---|---|---|---|---|",
    ]
    for row in rows:
        lines.append(
            f"| {row.threshold:.2f} | {row.injected_pass}/{row.injected_total} | {row.injected_wrong} | "
            f"{row.injected_abstained} | {row.false_positives}/{row.controls_total} | "
            f"{row.unknown_abstained}/{row.unknown_total} | {row.unknown_named} |"
        )
    lines += ["", "## Where the scores sit", ""]
    lines.append(
        f"- Lowest top score among faults the rules rank correctly: **{fmt(margin.lowest_correct)}** "
        f"({margin.lowest_correct_trial or '-'}). A threshold above it turns that trial into an abstention."
    )
    lines.append(
        f"- Highest top score among negative controls: **{fmt(margin.highest_control)}** "
        f"({margin.highest_control_trial or '-'}). A threshold at or below it makes that control a false positive."
    )
    lines.append(f"- Highest top score among faults ranked to the wrong cause: {fmt(margin.highest_wrong)}.")
    lines.append(f"- Highest top score among unknown-fault trials: {fmt(margin.highest_unknown)}.")
    interval = margin.interval
    if interval:
        lines.append(
            f"- A threshold in ({interval[0]:.4f}, {interval[1]:.4f}] keeps every correctly ranked fault "
            f"diagnosed and every control quiet: a margin of {interval[1] - interval[0]:.4f}."
        )
    else:
        lines.append(
            "- **No threshold separates them**: the highest control score is not below the lowest correct "
            "score, so any threshold trades a false positive for a missed fault."
        )
    return "\n".join(lines) + "\n"


def write_threshold_report(
    trials_dir: pathlib.Path,
    reports_dir: pathlib.Path,
    grid: Sequence[float] = DEFAULT_GRID,
) -> tuple[pathlib.Path, list[Row], Margin]:
    records = load_trials(trials_dir)
    rows = sweep(records, grid)
    margin = margins(records)
    reports_dir.mkdir(parents=True, exist_ok=True)
    path = reports_dir / "threshold-sweep.md"
    path.write_text(
        render(rows, margin, len(usable(records)), correlation_engine.CORRELATION_VERSION),
        encoding="utf-8",
    )
    return path, rows, margin
