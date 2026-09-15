"""Specifies the fine-tuning dataset export: turns the trial records
and frozen snapshots this project has actually accumulated into
instruction-tuning examples for the LLM reasoning stage.

Every example's target answer must itself pass the same guardrails a
live model's answer would -- an ungrounded training target would teach
a model to imitate exactly the failure mode guardrails.validate()
exists to catch.
"""
from __future__ import annotations

import json

from incidentgpt.reasoning import guardrails

from evaluation.training import export


def _snapshot(tmp_path, snapshot_id, evidence_summary, scope=None):
    directory = tmp_path / snapshot_id
    directory.mkdir()
    (directory / "evidence_summary.json").write_text(json.dumps(evidence_summary), encoding="utf-8")
    (directory / "topology.json").write_text(
        json.dumps(scope or {"namespace": "demo", "deployment": "payment"}), encoding="utf-8"
    )


MEMORY_SUMMARY = {
    "oom_killed_count": {"value": 5, "evidence_refs": ["k8s_resource_event:1"]},
    "memory_peak_ratio": {"value": 0.98, "evidence_refs": ["prometheus:memory_ratio"]},
    "restart_delta": {"value": 1, "evidence_refs": ["k8s_resource_event:2"]},
}


def _trial(trial_id="TRIAL-0001", category="memory_exhaustion", taxonomy_status="known",
           acceptable_labels=("memory_exhaustion",), snapshot_id="EVT-0001-v1",
           correlation_result=None):
    return {
        "trial_id": trial_id,
        "evidence_snapshot_id": snapshot_id,
        "ground_truth": {
            "category": category,
            "taxonomy_status": taxonomy_status,
            "acceptable_labels": list(acceptable_labels),
        },
        "correlation_result": correlation_result,
    }


# --- known category -----------------------------------------------------

def test_a_known_category_becomes_a_confirm_candidate_target(tmp_path):
    _snapshot(tmp_path, "EVT-0001-v1", MEMORY_SUMMARY)
    example = export.build_example(_trial(), tmp_path)
    target = example["messages"][2]["tool_calls"][0]["function"]["arguments"]
    assert target["decision"] == "confirm_candidate"
    assert target["selected_hypothesis"] == "memory_exhaustion"


def test_supporting_evidence_is_drawn_from_the_categorys_own_rule_features(tmp_path):
    """Not every feature in the snapshot -- only the ones
    correlation.rules.RULES actually scores memory_exhaustion on, so
    the target cites the same evidence the deterministic rule would."""
    _snapshot(tmp_path, "EVT-0001-v1", MEMORY_SUMMARY)
    example = export.build_example(_trial(), tmp_path)
    target = example["messages"][2]["tool_calls"][0]["function"]["arguments"]
    assert set(target["supporting_evidence"]) == {
        "k8s_resource_event:1", "prometheus:memory_ratio", "k8s_resource_event:2"
    }


def test_every_generated_target_passes_its_own_guardrails_check(tmp_path):
    """The point of the whole export: a training target that would
    itself be rejected by guardrails.validate() is not a target worth
    training towards."""
    _snapshot(tmp_path, "EVT-0001-v1", MEMORY_SUMMARY)
    example = export.build_example(_trial(), tmp_path)
    target = example["messages"][2]["tool_calls"][0]["function"]["arguments"]
    allowed_refs = {ref for feature in MEMORY_SUMMARY.values() for ref in feature["evidence_refs"]}
    verdict = guardrails.validate(target, allowed_refs)
    assert verdict["grounded"] is True


# --- negative control -----------------------------------------------------

def test_a_negative_control_becomes_an_abstain_target(tmp_path):
    _snapshot(tmp_path, "EVT-0002-v1", {})
    trial = _trial(trial_id="TRIAL-0002", category=None, taxonomy_status=None,
                    acceptable_labels=(), snapshot_id="EVT-0002-v1")
    example = export.build_example(trial, tmp_path)
    target = example["messages"][2]["tool_calls"][0]["function"]["arguments"]
    assert target["decision"] == "abstain"
    assert target["selected_hypothesis"] is None


# --- unknown-to-rules -----------------------------------------------------

def test_an_unknown_to_rules_category_becomes_a_propose_new_target(tmp_path):
    summary = {"error_rate_delta": {"value": 0.4, "evidence_refs": ["loki:dns_errors"]}}
    _snapshot(tmp_path, "EVT-0003-v1", summary)
    trial = _trial(
        trial_id="TRIAL-0003", category="dns_resolution_failure", taxonomy_status="unknown_to_rules",
        acceptable_labels=("dns_resolution_failure", "dns_failure"), snapshot_id="EVT-0003-v1",
    )
    example = export.build_example(trial, tmp_path)
    target = example["messages"][2]["tool_calls"][0]["function"]["arguments"]
    assert target["decision"] == "propose_new"
    assert target["selected_hypothesis"] == "dns_resolution_failure"
    assert target["supporting_evidence"] == ["loki:dns_errors"]


# --- skipped, not fabricated -----------------------------------------------------

def test_a_diagnosable_trial_with_nothing_to_cite_is_skipped_not_fabricated(tmp_path):
    """A category assigned with zero evidence_refs anywhere in the
    snapshot has nothing honest to cite -- excluded from the dataset
    entirely rather than trained on with an empty citation list, which
    guardrails.validate() would (correctly) reject as unsupported."""
    _snapshot(tmp_path, "EVT-0004-v1", {"oom_killed_count": {"value": 0, "evidence_refs": []}})
    example = export.build_example(_trial(trial_id="TRIAL-0004", snapshot_id="EVT-0004-v1"), tmp_path)
    assert example is None


def test_a_trial_with_no_snapshot_id_is_skipped(tmp_path):
    trial = _trial(snapshot_id=None)
    assert export.build_example(trial, tmp_path) is None


def test_a_trial_whose_snapshot_is_not_present_locally_is_skipped(tmp_path):
    trial = _trial(snapshot_id="EVT-does-not-exist-v1")
    assert export.build_example(trial, tmp_path) is None


# --- dataset-level -----------------------------------------------------

def test_export_dataset_skips_bad_trials_and_keeps_good_ones(tmp_path):
    trials_dir = tmp_path / "trials"
    trials_dir.mkdir()
    _snapshot(tmp_path, "EVT-0001-v1", MEMORY_SUMMARY)
    good = _trial()
    bad = _trial(trial_id="TRIAL-0002", snapshot_id=None)
    for trial in (good, bad):
        (trials_dir / f"{trial['trial_id']}.json").write_text(json.dumps(trial), encoding="utf-8")

    examples = export.export_dataset(trials_dir, tmp_path)
    assert len(examples) == 1
    assert examples[0]["provenance"]["trial_id"] == "TRIAL-0001"


def test_write_dataset_produces_one_json_object_per_line(tmp_path):
    _snapshot(tmp_path, "EVT-0001-v1", MEMORY_SUMMARY)
    examples = [export.build_example(_trial(), tmp_path)]
    path = export.write_dataset(examples, tmp_path / "out" / "train.jsonl")
    lines = path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["provenance"]["trial_id"] == "TRIAL-0001"
