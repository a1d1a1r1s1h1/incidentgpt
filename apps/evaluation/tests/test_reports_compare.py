"""Specifies the ablation comparison report: live and replayed
configurations laid out side by side, scored by the same rule, with a
configuration that could not run stating why rather than vanishing.
"""
from __future__ import annotations

import json

from evaluation.reports import compare


def _write(directory, name, record):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / name).write_text(json.dumps(record), encoding="utf-8")


def _scored(trial_id, outcome, configuration="rules_only"):
    return {
        "trial_id": trial_id,
        "pipeline": {"configuration": configuration, "correlation_version": "1.2"},
        "scoring": {"outcome": outcome},
        "excluded": False,
    }


def test_live_trials_are_grouped_and_bucketed_by_their_own_configuration(tmp_path):
    live_dir = tmp_path / "trials"
    _write(live_dir, "TRIAL-0001.json", _scored("TRIAL-0001", "PASS"))
    _write(live_dir, "TRIAL-0002.json", _scored("TRIAL-0002", "FAIL"))

    comparison = compare.compare(live_dir, tmp_path / "replay")

    assert comparison["rules_only"]["source"] == "live"
    assert comparison["rules_only"]["trials"] == 2
    assert comparison["rules_only"]["passed"] == 1


def _versioned(trial_id, outcome, version, configuration="rules_only"):
    record = _scored(trial_id, outcome, configuration)
    record["pipeline"]["correlation_version"] = version
    return record


def test_live_trials_from_an_older_rule_version_are_not_pooled_with_the_current_one(tmp_path):
    """Trials from before Phase 11's rule changes are not comparable to
    trials after -- averaging them into one figure describes no system
    that ever existed. This is the same discipline
    reports.generate.summarize() already applies; compare() must not
    reintroduce the mistake it was built to avoid."""
    live_dir = tmp_path / "trials"
    _write(live_dir, "TRIAL-0001.json", _versioned("TRIAL-0001", "PASS", "1.0"))
    _write(live_dir, "TRIAL-0002.json", _versioned("TRIAL-0002", "FAIL", "1.0"))
    _write(live_dir, "TRIAL-0003.json", _versioned("TRIAL-0003", "PASS", "1.2"))

    comparison = compare.compare(live_dir, tmp_path / "replay")

    # Only the current version's trial counts -- pooling all three
    # would report 2/3 (66.7%) from two rule sets that were never the
    # same pipeline.
    assert comparison["rules_only"]["trials"] == 1
    assert comparison["rules_only"]["passed"] == 1
    assert comparison["rules_only"]["correlation_version"] == "1.2"


def test_replay_configurations_are_read_from_their_own_subdirectory(tmp_path):
    replay_dir = tmp_path / "replay" / "rules_only"
    _write(
        replay_dir,
        "REPLAY-TRIAL-0001-rules_only.json",
        {"trial_id": "x", "scoring": {"outcome": "PASS"}, "excluded": False},
    )

    comparison = compare.compare(tmp_path / "trials", tmp_path / "replay")

    assert comparison["rules_only (replay)"]["source"] == "replay"
    assert comparison["rules_only (replay)"]["trials"] == 1


def test_a_configuration_with_only_excluded_trials_still_gets_a_row(tmp_path):
    replay_dir = tmp_path / "replay" / "llm_only"
    _write(
        replay_dir,
        "REPLAY-TRIAL-0001-llm_only.json",
        {
            "trial_id": "x",
            "scoring": None,
            "excluded": True,
            "excluded_reason": "llm_only requires an LLM provider; none was supplied",
        },
    )

    comparison = compare.compare(tmp_path / "trials", tmp_path / "replay")

    row = comparison["llm_only (replay)"]
    assert row["trials"] == 0
    assert row["excluded_trials"] == 1
    assert "requires an LLM provider" in row["excluded_reasons"][0]


def test_a_configuration_with_no_recorded_trials_at_all_is_simply_absent(tmp_path):
    comparison = compare.compare(tmp_path / "trials", tmp_path / "replay")
    assert "full (replay)" not in comparison


def test_markdown_renders_a_row_for_every_bucket_including_not_run_ones(tmp_path):
    comparison = {
        "rules_only": {
            "source": "live", "trials": 10, "passed": 8, "failed": 1, "abstained": 1,
            "not_detected": 0, "pass_rate": 0.8, "wilson_lower": 0.49, "wilson_upper": 0.94,
            "confidence": 0.95,
        },
        "llm_only (replay)": {
            "source": "replay", "trials": 0, "excluded_trials": 10,
            "excluded_reasons": ["llm_only requires an LLM provider; none was supplied"],
        },
    }
    markdown = compare.render_markdown(comparison)
    assert "rules_only" in markdown and "80.0%" in markdown
    assert "llm_only (replay)" in markdown and "not run:" in markdown


def test_write_comparison_produces_both_a_markdown_and_a_json_file(tmp_path):
    live_dir = tmp_path / "trials"
    _write(live_dir, "TRIAL-0001.json", _scored("TRIAL-0001", "PASS"))

    md_path, comparison = compare.write_comparison(
        live_dir, tmp_path / "replay", tmp_path / "reports_out"
    )

    assert md_path.exists()
    assert (tmp_path / "reports_out" / "pipeline-comparison.json").exists()
    assert comparison["rules_only"]["trials"] == 1
