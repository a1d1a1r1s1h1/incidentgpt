"""The offline threshold sweep (Task 19).

Two kinds of test. The arithmetic of the sweep and of the safe interval is checked against a stand-in
for the rules whose scores are known. And the real thing is checked against the real trial files: a
recorded trial, re-run through the live engine, must give back what was recorded -- which is what
makes an offline tuning run mean anything.
"""
import pathlib

import incidentgpt.correlation.engine as engine
import pytest

from evaluation import cli
from evaluation.reports import threshold
from evaluation.reports.generate import load_trials

TRIALS_DIR = pathlib.Path(__file__).resolve().parents[1] / "trials"


def _record(trial_id, *, category="memory_exhaustion", status="known", opened=1, excluded=False):
    return {
        "trial_id": trial_id,
        "excluded": excluded,
        "incidents_opened": opened,
        "evidence_summary": {"stub": True} if opened else None,
        "ground_truth": {
            "category": category,
            "taxonomy_status": status,
            "acceptable_labels": [category] if category else [],
        },
    }


class _Rules:
    """Stands in for the rules: each trial id has a fixed top score and category."""

    def __init__(self, scores):
        self.scores = scores
        self.current = None

    def __call__(self, evidence_summary):
        top, category = self.scores[self.current]
        candidate = top >= engine.ABSTAIN_THRESHOLD
        return {
            "decision": "candidate" if candidate else "no_diagnosis",
            "top_category": category if candidate else None,
            "top_score": top,
        }


@pytest.fixture
def fake_rules(monkeypatch):
    scores = {
        "A": (0.60, "memory_exhaustion"),  # a fault, ranked correctly and confidently
        "B": (0.40, "memory_exhaustion"),  # a fault, ranked correctly, lower
        "C": (0.65, "network_latency"),  # a fault ranked to the WRONG cause
        "N1": (0.25, "memory_exhaustion"),  # a control the rules half-believe
        "N2": (0.10, "memory_exhaustion"),
        "U": (0.45, "dependency_outage"),  # an unknown fault, named as a known one
    }
    rules = _Rules(scores)
    real = threshold.rescore

    def rescore_with_current(record, value):
        rules.current = record["trial_id"]
        return real(record, value)

    monkeypatch.setattr(threshold.correlation_engine, "correlate", rules)
    monkeypatch.setattr(threshold, "rescore", rescore_with_current)
    return rules


RECORDS = [
    _record("A"),
    _record("B"),
    _record("C"),
    _record("N1", category=None),
    _record("N2", category=None),
    _record("U", category="dns_failure", status="unknown_to_rules"),
]


def test_a_higher_threshold_trades_false_positives_for_missed_faults(fake_rules):
    rows = {row.threshold: row for row in threshold.sweep(RECORDS, [0.20, 0.30, 0.50, 0.70])}

    # Low: the half-believed control N1 (0.25) is diagnosed, a false positive; N2 (0.10) stays quiet.
    assert (rows[0.20].false_positives, rows[0.20].injected_pass) == (1, 2)
    # Middle: both controls quiet, both correctly ranked faults still diagnosed.
    assert (rows[0.30].false_positives, rows[0.30].injected_pass) == (0, 2)
    # Higher: B (0.40) is now an abstention; A passes, C is still named (wrong), U now abstains.
    assert (rows[0.50].injected_pass, rows[0.50].injected_abstained) == (1, 1)
    assert rows[0.50].unknown_abstained == 1
    # Highest: everything abstains.
    assert rows[0.70].injected_pass == 0


def test_a_wrong_cause_stays_wrong_until_the_threshold_silences_it(fake_rules):
    rows = {row.threshold: row for row in threshold.sweep(RECORDS, [0.30, 0.70])}
    assert rows[0.30].injected_wrong == 1  # C: named, with confidence, and wrong
    assert rows[0.70].injected_wrong == 0  # abstained instead


def test_the_unknown_fault_is_reported_apart_from_the_known_classes(fake_rules):
    row = threshold.sweep(RECORDS, [0.30])[0]
    assert row.unknown_total == 1 and row.unknown_named == 1
    assert row.injected_total == 3  # A, B, C: the unknown fault is not folded into accuracy


def test_the_safe_interval_lies_between_the_loudest_control_and_the_quietest_correct_fault(fake_rules):
    margin = threshold.margins(RECORDS)
    assert (margin.highest_control, margin.highest_control_trial) == (0.25, "N1")
    assert (margin.lowest_correct, margin.lowest_correct_trial) == (0.40, "B")
    assert margin.highest_wrong == 0.65 and margin.highest_unknown == 0.45
    assert margin.interval == (0.25, 0.40)


def test_when_a_control_outscores_a_correct_fault_no_threshold_separates_them(fake_rules):
    fake_rules.scores["N1"] = (0.55, "memory_exhaustion")
    margin = threshold.margins(RECORDS)
    assert margin.interval is None
    text = threshold.render(threshold.sweep(RECORDS, [0.30]), margin, 6, "x")
    assert "No threshold separates them" in text


def test_the_engines_threshold_is_put_back_even_when_the_rules_fail(monkeypatch):
    before = engine.ABSTAIN_THRESHOLD

    def boom(evidence_summary):
        raise RuntimeError("rules failed")

    monkeypatch.setattr(threshold.correlation_engine, "correlate", boom)
    with pytest.raises(RuntimeError):
        threshold.rescore(_record("A"), 0.9)
    assert engine.ABSTAIN_THRESHOLD == before


def test_trials_that_cannot_be_rerun_are_left_out():
    records = [
        _record("kept"),
        _record("excluded", excluded=True),
        _record("never-detected", opened=0),
        {**_record("no-evidence"), "evidence_summary": None},
    ]
    assert [r["trial_id"] for r in threshold.usable(records)] == ["kept"]


def test_the_grid_is_inclusive_and_rounded():
    assert cli.threshold_grid(0.30, 0.40, 0.05) == [0.30, 0.35, 0.40]
    with pytest.raises(SystemExit):
        cli.threshold_grid(0.5, 0.2, 0.05)
    with pytest.raises(SystemExit):
        cli.threshold_grid(0.2, 0.5, 0)


# --- against the real trial files ------------------------------------------


def test_a_recorded_trial_rerun_offline_gives_back_what_was_recorded():
    """The point of an offline sweep: the rules are deterministic, so a stored trial's evidence summary
    re-run through the live engine at the live threshold must reproduce the decision and the cause that
    were recorded. Only trials scored by the current rules are comparable."""
    records = [
        r
        for r in threshold.usable(load_trials(TRIALS_DIR))
        if (r.get("correlation_result") or {}).get("correlation_version") == engine.CORRELATION_VERSION
    ]
    assert len(records) >= 15, "expected the recorded trials of the current rules"  # 18 when written
    for record in records:
        again = threshold.rescore(record, engine.ABSTAIN_THRESHOLD)["result"]
        recorded = record["correlation_result"]
        assert (again["decision"], again["top_category"]) == (
            recorded["decision"],
            recorded["top_category"],
        ), record["trial_id"]


def test_the_sweep_runs_on_the_real_trials_and_the_live_threshold_is_in_the_grid():
    rows = threshold.sweep(load_trials(TRIALS_DIR), threshold.DEFAULT_GRID)
    assert engine.ABSTAIN_THRESHOLD in [row.threshold for row in rows]
    assert all(row.injected_total > 0 for row in rows)


def test_the_tune_command_writes_its_report(tmp_path, capsys):
    status = cli.main(["--trials-dir", str(TRIALS_DIR), "--reports-dir", str(tmp_path), "tune"])
    assert status == 0
    report = (tmp_path / "threshold-sweep.md").read_text(encoding="utf-8")
    assert "Development-set evidence, not a freeze" in report
    assert "| threshold |" in report
    assert "threshold interval" in capsys.readouterr().out
