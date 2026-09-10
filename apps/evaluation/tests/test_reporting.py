"""How results are grouped in the report.

These are claims about what a reported number means, so they are worth
pinning: a headline accuracy figure that quietly absorbed the
unknown-fault trial, or dropped an excluded one, would be wrong in a
way no reader of the report could detect.
"""
from evaluation.reports.generate import partition, render_markdown, summarize


def _record(
    trial_id,
    experiment_id,
    category,
    outcome,
    predicted=None,
    taxonomy_status="known",
):
    return {
        "trial_id": trial_id,
        "experiment": {"experiment_id": experiment_id},
        "ground_truth": {
            "category": category,
            "taxonomy_status": taxonomy_status,
            "acceptable_labels": [category] if category else [],
        },
        "excluded": False,
        "excluded_reason": None,
        "pipeline": {"correlation_version": "1.0", "abstain_threshold": 0.35},
        "correlation_result": {"top_score": 0.77},
        "scoring": {
            "outcome": outcome,
            "predicted_category": predicted,
            "false_positive": category is None and outcome == "FAIL",
        },
        "evidence_snapshot_id": f"EVT-{trial_id}-v1",
    }


def _known(trial_id, outcome, predicted="memory_exhaustion"):
    return _record(trial_id, "memory-exhaustion-100MB", "memory_exhaustion", outcome, predicted)


def _unknown(outcome, predicted):
    return _record(
        "TRIAL-9000",
        "unknown-fault-dns",
        "dns_failure",
        outcome,
        predicted,
        taxonomy_status="unknown_to_rules",
    )


def test_unknown_fault_is_excluded_from_the_headline_accuracy():
    """One held-out fault from outside the taxonomy is not a sample from
    the same population. Averaging it in would move the number without
    informing it."""
    records = [_known("TRIAL-0001", "PASS"), _known("TRIAL-0002", "PASS")]
    with_unknown = records + [_unknown("FAIL", "dependency_outage")]

    baseline = summarize(records)["fault_trials"]
    result = summarize(with_unknown)

    assert result["fault_trials"] == baseline
    assert result["fault_trials"]["trials"] == 2
    assert result["fault_trials"]["pass_rate"] == 1.0


def test_the_unknown_fault_is_still_reported_rather_than_dropped():
    records = [_known("TRIAL-0001", "PASS"), _unknown("FAIL", "dependency_outage")]
    summary = summarize(records)
    assert summary["unknown_fault_trials"] == [
        {
            "trial_id": "TRIAL-9000",
            "experiment_id": "unknown-fault-dns",
            "ground_truth": "dns_failure",
            "predicted": "dependency_outage",
            "outcome": "FAIL",
        }
    ]

    markdown = render_markdown(records, summary)
    assert "## Unknown-fault trial" in markdown
    assert "dependency_outage" in markdown


def test_an_abstention_on_the_unknown_fault_is_reported_as_such():
    summary = summarize([_unknown("ABSTAINED", None)])
    assert summary["fault_trials"] is None
    assert summary["unknown_fault_trials"][0]["outcome"] == "ABSTAINED"


def test_negative_controls_stay_in_their_own_group():
    records = [
        _known("TRIAL-0001", "PASS"),
        _record("TRIAL-0002", "negative-control", None, "PASS"),
    ]
    summary = summarize(records)
    assert summary["fault_trials"]["trials"] == 1
    assert summary["negative_controls"]["trials"] == 1
    assert summary["false_positives"] == 0


def test_excluded_trials_are_kept_and_named_not_silently_dropped():
    """Deleting a trial excluded for a methodological reason would hide
    the reason it was run wrong in the first place."""
    records = [
        _known("TRIAL-0001", "PASS"),
        _known("TRIAL-0002", "FAIL", predicted="cpu_throttling"),
    ]
    records[1]["excluded"] = True
    records[1]["excluded_reason"] = "contaminated evidence window"

    included, excluded = partition(records)
    assert [r["trial_id"] for r in included] == ["TRIAL-0001"]
    assert [r["trial_id"] for r in excluded] == ["TRIAL-0002"]

    summary = summarize(records)
    assert summary["fault_trials"]["trials"] == 1
    assert summary["excluded_trials"] == [
        {
            "trial_id": "TRIAL-0002",
            "experiment_id": "memory-exhaustion-100MB",
            "reason": "contaminated evidence window",
        }
    ]
    assert "contaminated evidence window" in render_markdown(records, summary)


def test_trials_from_an_earlier_rule_version_are_not_pooled():
    """Correlation changed materially during Phase 11 -- categories
    added, weights rebalanced, a signal's inputs corrected. Averaging
    accuracy from before and after describes no system that ever
    existed."""
    old = _known("TRIAL-0001", "FAIL", predicted="cpu_throttling")
    old["pipeline"]["correlation_version"] = "1.0"
    new = _known("TRIAL-0002", "PASS")
    new["pipeline"]["correlation_version"] = "1.1"

    summary = summarize([old, new])
    assert summary["correlation_version"] == "1.1"
    assert summary["fault_trials"]["trials"] == 1
    assert summary["fault_trials"]["pass_rate"] == 1.0


def test_superseded_trials_are_listed_rather_than_discarded():
    old = _known("TRIAL-0001", "FAIL", predicted="cpu_throttling")
    old["pipeline"]["correlation_version"] = "1.0"
    new = _known("TRIAL-0002", "PASS")
    new["pipeline"]["correlation_version"] = "1.1"

    summary = summarize([old, new])
    assert summary["superseded_trials"] == [
        {
            "trial_id": "TRIAL-0001",
            "experiment_id": "memory-exhaustion-100MB",
            "correlation_version": "1.0",
            "outcome": "FAIL",
        }
    ]

    markdown = render_markdown([old, new], summary)
    assert "## Superseded trials" in markdown
    assert "TRIAL-0001" in markdown
    # ...but its outcome must not appear in the main trials table.
    main = markdown.split("## Superseded trials")[0]
    assert "TRIAL-0002" in main
    assert "TRIAL-0001" not in main


def test_a_single_version_reports_nothing_as_superseded():
    records = [_known("TRIAL-0001", "PASS"), _known("TRIAL-0002", "PASS")]
    summary = summarize(records)
    assert summary["superseded_trials"] == []
    assert summary["fault_trials"]["trials"] == 2
