"""Pass rates of the recorded live trials, split by correlation rule version.

`evaluation report` pools only trials that share a rule version and reports the latest one, so
older versions' results are not visible in it. This prints every version side by side (the
history behind the M2 gate record, docs/milestones/m2-gate-record.md), as markdown, with
95% Wilson intervals from the evaluation package's own scoring code.

Trials the project marked `excluded` (with a stated methodological reason, see
docs/experiments/evaluation-validity.md) are left out of the tables, as they are in
`evaluation report`; they are listed above the tables so nothing is hidden. Pass
`--include-excluded` to count them anyway.

    python scripts/trials_by_version.py [--include-excluded] [apps/evaluation/trials]
"""
from __future__ import annotations

import json
import pathlib
import sys

from evaluation.scoring.metrics import wilson_interval

DEFAULT_TRIALS = pathlib.Path("apps/evaluation/trials")


def group_of(ground_truth: dict) -> str:
    if ground_truth.get("taxonomy_status") != "known":
        return "unknown fault (held out)"
    return "negative control" if ground_truth.get("category") is None else "injected fault"


def load(trials_dir: pathlib.Path) -> list[dict]:
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(trials_dir.glob("TRIAL-*.json"))]


def version_of(trial: dict) -> str:
    # The first trials were run before the version was recorded.
    return trial["pipeline"].get("correlation_version") or "unversioned"


def cell(passed: int, total: int) -> str:
    low, high = wilson_interval(passed, total)
    return f"{passed}/{total} ({passed / total:.3f}; {low:.3f}-{high:.3f})"


def table(trials: list[dict], rows: list[str], row_of, columns: list[str], column_of) -> list[str]:
    counts: dict[tuple[str, str], list[int]] = {}
    for trial in trials:
        key = (row_of(trial), column_of(trial))
        passed, total = counts.setdefault(key, [0, 0])
        counts[key] = [passed + (trial["scoring"]["outcome"] == "PASS"), total + 1]
    lines = ["| Rule version | " + " | ".join(columns) + " |", "|---|" + "---|" * len(columns)]
    for row in rows:
        cells = [cell(*counts[(row, c)]) if (row, c) in counts else "-" for c in columns]
        lines.append(f"| {row} | " + " | ".join(cells) + " |")
    return lines


def main(argv: list[str]) -> int:
    include_excluded = "--include-excluded" in argv
    paths = [a for a in argv[1:] if not a.startswith("--")]
    everything = load(pathlib.Path(paths[0]) if paths else DEFAULT_TRIALS)
    excluded = [t for t in everything if t.get("excluded")]
    trials = everything if include_excluded else [t for t in everything if not t.get("excluded")]
    versions = sorted({version_of(t) for t in trials})
    print(f"{len(everything)} recorded trial files; {len(trials)} counted below"
          + (" (excluded trials included)." if include_excluded else f", {len(excluded)} excluded:"))
    if not include_excluded:
        for t in excluded:
            print(f"  - {t['trial_id']} ({t['experiment']['experiment_id']}, rules {version_of(t)}, "
                  f"scored {t['scoring']['outcome']}): {t.get('excluded_reason')}")
    print("Cells: passed/total (rate; 95% Wilson interval).\n")
    print("All trials, by kind of trial\n")
    groups = ["injected fault", "negative control", "unknown fault (held out)"]
    print("\n".join(table(trials, versions, version_of, groups, lambda t: group_of(t["ground_truth"]))))

    memory = [t for t in trials if t["experiment"]["experiment_id"].startswith("memory-exhaustion")]
    print("\nMemory exhaustion only (the M2 gate's failure class)\n")
    print("\n".join(table(memory, versions, version_of, ["memory exhaustion"], lambda t: "memory exhaustion")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
