"""Shadow reasoning scored against the injected ground truth, beside the live rules.

The shadow worker (ADR-007) records what a model said about an incident, and never the diagnosis. For the
incidents behind the recorded trials the truth is known, so that result can be scored exactly as the replay
rows are (the same adaptation, `evaluation.scoring.trial.score_trial`) and put next to what the rules did on
the same incidents.

Read-only. Needs DATABASE_URL (the Postgres forward) and the evaluation package (the repo's venv):

    python scripts/shadow_vs_ground_truth.py [--provider lovable-gateway] [--model google/gemini-3.8-flash] \
        [apps/evaluation/trials]

What this does and does not show (the output repeats it): these are the development trials, the ones the rules
were tuned on, not a held-out set; the model is handed the rules' ranked hypotheses, so agreement with the
rules is partly by construction; and several classes have only a handful of trials.
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import pathlib
import sys

import psycopg

from evaluation.replay.configurations import _from_diagnosis
from evaluation.scoring.metrics import wilson_interval
from evaluation.scoring.trial import score_trial

DEFAULT_TRIALS = pathlib.Path("apps/evaluation/trials")


def group_of(ground_truth: dict) -> str:
    """The same grouping as scripts/trials_by_version.py and the M2 gate record."""
    if ground_truth.get("taxonomy_status") != "known":
        return "unknown fault (held out)"
    return "negative control" if ground_truth.get("category") is None else "injected fault"


def load_trials(directory: pathlib.Path) -> dict[str, dict]:
    """Counted trials that reached an incident, keyed by that incident's id."""
    trials: dict[str, dict] = {}
    for path in sorted(directory.glob("TRIAL-*.json")):
        record = json.loads(path.read_text(encoding="utf-8"))
        if record.get("excluded") or not record.get("prediction_incident_id"):
            continue
        trials[str(record["prediction_incident_id"])] = record
    return trials


def load_shadow(database_url: str, incident_ids: list[str], provider: str, model: str | None) -> dict[str, dict]:
    """The newest shadow result per incident, for the given provider (and model, if named)."""
    sql = """
        SELECT DISTINCT ON (e.incident_id) e.incident_id::text, e.payload->'result'
        FROM incident_events e
        WHERE e.event_type = 'reasoning_shadow'
          AND e.incident_id = ANY(%s::uuid[])
          AND e.payload->'result'->'provider'->>'name' = %s
          AND (%s::text IS NULL OR e.payload->'result'->'provider'->>'model' = %s)
        ORDER BY e.incident_id, e.occurred_at DESC
    """
    with psycopg.connect(database_url) as conn:
        rows = conn.execute(sql, (incident_ids, provider, model, model)).fetchall()
    return {incident_id: result for incident_id, result in rows}


def outcome_of(trial: dict, diagnosis: dict) -> str:
    truth = trial["ground_truth"]
    return score_trial(
        truth.get("category"),
        tuple(truth.get("acceptable_labels") or ()),
        _from_diagnosis(diagnosis)["correlation_result"],
        incidents_opened=1,
    )["outcome"]


def line(label: str, counts: collections.Counter) -> str:
    total = sum(counts.values())
    low, high = wilson_interval(counts["PASS"], total)
    return (
        f"| {label} | {total} | {counts['PASS']} | {counts['FAIL']} | {counts['ABSTAINED']} | "
        f"{counts['PASS'] / total:.1%} [{low:.2f}-{high:.2f}] |"
    )


HEADER = "| | trials | PASS | FAIL | ABSTAINED | pass rate [95% Wilson] |\n|---|---|---|---|---|---|"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("trials_dir", nargs="?", type=pathlib.Path, default=DEFAULT_TRIALS)
    parser.add_argument("--provider", default="lovable-gateway", help="provider name recorded in the result")
    parser.add_argument("--model", help="restrict to one model id")
    args = parser.parse_args(argv)

    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        print("DATABASE_URL is not set (the Postgres forward).", file=sys.stderr)
        return 2
    trials = load_trials(args.trials_dir)
    shadow = load_shadow(database_url, list(trials), args.provider, args.model)
    scored = {incident_id: (trials[incident_id], diagnosis) for incident_id, diagnosis in shadow.items()}
    if not scored:
        print("No shadow result for any trial incident.")
        return 1

    shadow_all, rules_all = collections.Counter(), collections.Counter()
    by_group: dict[str, list[collections.Counter]] = collections.defaultdict(
        lambda: [collections.Counter(), collections.Counter()]
    )
    by_class: dict[str, list[collections.Counter]] = collections.defaultdict(
        lambda: [collections.Counter(), collections.Counter()]
    )
    not_pass = []
    for trial, diagnosis in scored.values():
        mine = outcome_of(trial, diagnosis)
        rules = trial["scoring"]["outcome"]
        truth = trial["ground_truth"]
        shadow_all[mine] += 1
        rules_all[rules] += 1
        for table, key in ((by_group, group_of(truth)), (by_class, str(truth.get("category")))):
            table[key][0][mine] += 1
            table[key][1][rules] += 1
        if mine != "PASS":
            said = "(abstained)" if diagnosis.get("decision") == "abstain" else diagnosis.get("selected_hypothesis")
            not_pass.append((trial["trial_id"], str(truth.get("category")), mine, said, rules))

    model = args.model or "any model"
    print(f"## Shadow reasoning ({args.provider}, {model}) against the injected truth\n")
    print(
        f"{len(scored)} of {len(trials)} counted trials that reached an incident have such a result. "
        "The rules row is what the live pipeline did on the same incidents.\n"
    )
    print(HEADER)
    print(line("shadow reasoning", shadow_all))
    print(line("rules (live)", rules_all))
    for title, table in (("kind of trial", by_group), ("injected fault class", by_class)):
        print(f"\n### By {title}\n")
        print(HEADER)
        for key in sorted(table):
            print(line(f"{key}: shadow", table[key][0]))
            print(line(f"{key}: rules", table[key][1]))
    print("\n### Shadow results that were not a PASS\n")
    print("| trial | truth | shadow | what it said | rules |\n|---|---|---|---|---|")
    for trial_id, truth, mine, said, rules in not_pass:
        print(f"| {trial_id} | {truth} | {mine} | {said} | {rules} |")
    print(
        "\nRead it with care: development trials (the rules were tuned on them), not held out; the model is "
        "handed the rules' ranked hypotheses, so agreement is partly by construction; some classes are a handful "
        "of trials. An abstention on a negative control or an unknown fault is the behaviour wanted, but "
        "`score_trial` reports it as ABSTAINED, as it does for the rules."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
