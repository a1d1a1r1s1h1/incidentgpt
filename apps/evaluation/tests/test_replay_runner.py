"""Specifies the replay runner: joins a trial record to its frozen
snapshot, runs a configuration against it, and scores the result
against the same ground truth the live trial recorded.
"""
from __future__ import annotations

import json

import httpx
from incidentgpt.reasoning.engine import ReasoningEngine
from incidentgpt.reasoning.prompt import CaseContext
from incidentgpt.reasoning.provider import FakeProvider
from test_replay_configurations import _submit

from evaluation.replay import configurations, runner


def _write_snapshot(tmp_path, snapshot_id, summary):
    directory = tmp_path / snapshot_id
    directory.mkdir()
    (directory / "evidence_summary.json").write_text(json.dumps(summary), encoding="utf-8")
    (directory / "topology.json").write_text(
        json.dumps({"namespace": "demo", "deployment": "payment"}), encoding="utf-8"
    )
    return directory


MEMORY_TRIAL = {
    "trial_id": "TRIAL-0001",
    "ground_truth": {
        "category": "memory_exhaustion",
        "taxonomy_status": "known",
        "acceptable_labels": ["memory_exhaustion"],
    },
    "pipeline": {"configuration": "rules_only", "correlation_version": "1.2"},
    "evidence_snapshot_id": "EVT-0001-v1",
}
MEMORY_SUMMARY = {
    "oom_killed_count": {"value": 5, "evidence_refs": ["k8s_resource_event:1"]},
    "memory_peak_ratio": {"value": 0.98, "evidence_refs": ["prometheus:memory_ratio"]},
}


def test_replaying_rules_only_against_a_real_snapshot_shape_reproduces_the_category(tmp_path):
    _write_snapshot(tmp_path, "EVT-0001-v1", MEMORY_SUMMARY)
    record = runner.replay_trial(MEMORY_TRIAL, tmp_path, configurations.RULES_ONLY)
    assert record["scoring"]["outcome"] == "PASS"
    assert record["correlation_result"]["top_category"] == "memory_exhaustion"
    assert record["excluded"] is False


def test_a_replay_record_names_which_trial_and_snapshot_it_came_from(tmp_path):
    _write_snapshot(tmp_path, "EVT-0001-v1", MEMORY_SUMMARY)
    record = runner.replay_trial(MEMORY_TRIAL, tmp_path, configurations.RULES_ONLY)
    assert record["replay_of"]["trial_id"] == "TRIAL-0001"
    assert record["replay_of"]["evidence_snapshot_id"] == "EVT-0001-v1"
    assert record["trial_id"] == "REPLAY-TRIAL-0001-rules_only"


def test_replay_record_states_case_library(tmp_path):
    """Every replay record says whether the incident memory was in play and what it offered, so a result with
    memory and the ablation without it can never be mistaken for each other (ADR-011)."""
    _write_snapshot(tmp_path, "EVT-0001-v1", MEMORY_SUMMARY)
    offered = CaseContext("## Past incidents ...", ("a:1",), None, "2026-10-01T00:00:00+00:00", 8)

    def engine():
        return ReasoningEngine(FakeProvider([_submit()]))

    with_memory = runner.replay_trial(
        MEMORY_TRIAL, tmp_path, configurations.FULL, reasoning_engine=engine(),
        case_context_for=lambda scope, evidence, correlation: offered,
    )
    assert with_memory["pipeline"]["case_library"] == {
        "memory": True, "offered": ["a:1"], "unavailable": None, "as_of": "2026-10-01T00:00:00+00:00", "available": 8,
    }
    ablation = runner.replay_trial(
        MEMORY_TRIAL, tmp_path, configurations.FULL_NO_MEMORY, reasoning_engine=engine(),
        case_context_for=lambda scope, evidence, correlation: offered,
    )
    assert ablation["pipeline"]["case_library"] == {
        "memory": False, "offered": [], "unavailable": None, "as_of": None, "available": 0,
    }
    rules = runner.replay_trial(MEMORY_TRIAL, tmp_path, configurations.RULES_ONLY)
    assert rules["pipeline"]["case_library"]["memory"] is False


def test_an_llm_configuration_without_a_provider_is_excluded_not_scored_wrong(tmp_path):
    """Not running is not the same as failing -- an excluded trial
    carries no PASS/FAIL/ABSTAINED verdict at all, so it cannot
    silently drag an accuracy number down."""
    _write_snapshot(tmp_path, "EVT-0001-v1", MEMORY_SUMMARY)
    record = runner.replay_trial(MEMORY_TRIAL, tmp_path, configurations.LLM_ONLY)
    assert record["excluded"] is True
    assert record["excluded_reason"]
    assert record["scoring"] is None


def test_an_abstained_trial_with_no_snapshot_id_raises_a_specific_error(tmp_path):
    """A live trial that abstained never had a prediction_incident, so
    the harness never called the snapshot endpoint for it --
    evidence_snapshot_id is None, not merely a path that failed to
    resolve. This is real recorded data (six trials today), not a
    hypothetical edge case."""
    abstained_trial = {**MEMORY_TRIAL, "evidence_snapshot_id": None}
    try:
        runner.replay_trial(abstained_trial, tmp_path, configurations.RULES_ONLY)
        assert False, "expected FileNotFoundError"
    except FileNotFoundError as error:
        assert "no evidence_snapshot_id" in str(error)


def test_replay_all_excludes_an_abstained_trial_with_no_snapshot_id(tmp_path):
    abstained_trial = {**MEMORY_TRIAL, "trial_id": "TRIAL-0003", "evidence_snapshot_id": None}
    (tmp_path / "trials").mkdir()
    (tmp_path / "trials" / "TRIAL-0003.json").write_text(
        json.dumps(abstained_trial), encoding="utf-8"
    )
    records = runner.replay_all(tmp_path / "trials", tmp_path, configurations.RULES_ONLY)
    assert records[0]["excluded"] is True
    assert "no evidence_snapshot_id" in records[0]["excluded_reason"]


def test_a_missing_local_snapshot_excludes_that_trial_without_aborting_the_run(tmp_path):
    # No snapshot written at all -- replay_all must not raise.
    other_trial = {**MEMORY_TRIAL, "trial_id": "TRIAL-0002", "evidence_snapshot_id": "EVT-missing-v1"}
    (tmp_path / "trials").mkdir()
    for trial in (MEMORY_TRIAL, other_trial):
        (tmp_path / "trials" / f"{trial['trial_id']}.json").write_text(
            json.dumps(trial), encoding="utf-8"
        )
    _write_snapshot(tmp_path, "EVT-0001-v1", MEMORY_SUMMARY)

    records = runner.replay_all(tmp_path / "trials", tmp_path, configurations.RULES_ONLY)

    by_id = {r["replay_of"]["trial_id"]: r for r in records}
    assert by_id["TRIAL-0001"]["excluded"] is False
    assert by_id["TRIAL-0002"]["excluded"] is True
    assert "EVT-missing-v1" in by_id["TRIAL-0002"]["excluded_reason"]


def test_replay_all_persists_each_record_to_disk_when_given_an_output_dir(tmp_path):
    """A multi-hour run against a local model can be killed by anything
    from a driver hiccup to the host app restarting. Persisting only
    matters if it happens before the whole batch is done -- this pins
    that replay_all itself writes, not just the CLI after the fact."""
    _write_snapshot(tmp_path, "EVT-0001-v1", MEMORY_SUMMARY)
    other_trial = {**MEMORY_TRIAL, "trial_id": "TRIAL-0002"}
    (tmp_path / "trials").mkdir()
    for trial in (MEMORY_TRIAL, other_trial):
        (tmp_path / "trials" / f"{trial['trial_id']}.json").write_text(
            json.dumps(trial), encoding="utf-8"
        )
    output_dir = tmp_path / "out"

    records = runner.replay_all(
        tmp_path / "trials", tmp_path, configurations.RULES_ONLY, output_dir=output_dir
    )

    for record in records:
        path = output_dir / f"{record['trial_id']}.json"
        assert path.exists()
        assert json.loads(path.read_text(encoding="utf-8"))["trial_id"] == record["trial_id"]


def test_replay_all_resumes_by_skipping_a_trial_already_on_disk(tmp_path):
    """The point of persisting per trial is resuming without redoing
    work that already cost real GPU time. A trial whose record already
    exists must be loaded, not recomputed -- proven here by seeding a
    record a fresh run would never produce (FAIL where rules_only always
    scores this fixture PASS) and confirming it survives untouched."""
    _write_snapshot(tmp_path, "EVT-0001-v1", MEMORY_SUMMARY)
    other_trial = {**MEMORY_TRIAL, "trial_id": "TRIAL-0002"}
    (tmp_path / "trials").mkdir()
    for trial in (MEMORY_TRIAL, other_trial):
        (tmp_path / "trials" / f"{trial['trial_id']}.json").write_text(
            json.dumps(trial), encoding="utf-8"
        )
    output_dir = tmp_path / "out"
    output_dir.mkdir()
    stale_record = {
        "trial_id": "REPLAY-TRIAL-0001-rules_only",
        "replay_of": {"trial_id": "TRIAL-0001"},
        "excluded": False,
        "scoring": {"outcome": "FAIL"},
    }
    (output_dir / "REPLAY-TRIAL-0001-rules_only.json").write_text(
        json.dumps(stale_record), encoding="utf-8"
    )

    records = runner.replay_all(
        tmp_path / "trials", tmp_path, configurations.RULES_ONLY, output_dir=output_dir
    )

    by_id = {r["replay_of"]["trial_id"]: r for r in records}
    assert by_id["TRIAL-0001"]["scoring"]["outcome"] == "FAIL"  # loaded, not recomputed
    assert by_id["TRIAL-0002"]["scoring"]["outcome"] == "PASS"  # freshly replayed


class _TimingOutEngine:
    """A double for a real provider that has gone unreachable mid-run --
    a live model timeout, not a bug in this code."""

    def reason(self, scope, evidence_summary, correlation_result):
        raise httpx.ReadTimeout("timed out")


def test_a_provider_timeout_excludes_that_trial_without_aborting_the_run(tmp_path):
    """A multi-hour replay run against a local model will hit a slow or
    unreachable request eventually. One such trial must not cost every
    other trial's already-computed result, the same posture already
    taken for a missing snapshot."""
    _write_snapshot(tmp_path, "EVT-0001-v1", MEMORY_SUMMARY)
    other_trial = {**MEMORY_TRIAL, "trial_id": "TRIAL-0002"}
    (tmp_path / "trials").mkdir()
    for trial in (MEMORY_TRIAL, other_trial):
        (tmp_path / "trials" / f"{trial['trial_id']}.json").write_text(
            json.dumps(trial), encoding="utf-8"
        )

    records = runner.replay_all(
        tmp_path / "trials",
        tmp_path,
        configurations.LLM_ONLY,
        reasoning_engine=_TimingOutEngine(),
    )

    assert len(records) == 2
    for record in records:
        assert record["excluded"] is True
        assert "timed out" in record["excluded_reason"]
        assert record["scoring"] is None


# --- resume: which stored records may be reused --------------------------


class _Provider:
    def __init__(self, name, model):
        self.name, self.model = name, model


class _Engine:
    """A working engine that says which provider produced its diagnosis,
    as the real ReasoningEngine does."""

    def __init__(self, name="ollama", model="qwen2.5:7b-instruct"):
        self.provider = _Provider(name, model)
        self.calls = 0

    def reason(self, scope, evidence_summary, correlation_result):
        self.calls += 1
        return {
            "decision": "confirm_candidate",
            "selected_hypothesis": "memory_exhaustion",
            "provider": {"name": self.provider.name, "model": self.provider.model},
        }


def _one_trial(tmp_path, trial=MEMORY_TRIAL):
    (tmp_path / "trials").mkdir(exist_ok=True)
    (tmp_path / "trials" / f"{trial['trial_id']}.json").write_text(
        json.dumps(trial), encoding="utf-8"
    )
    output_dir = tmp_path / "out"
    output_dir.mkdir(exist_ok=True)
    return output_dir


def _seed(output_dir, configuration, record):
    name = f"REPLAY-TRIAL-0001-{configuration}.json"
    (output_dir / name).write_text(json.dumps(record), encoding="utf-8")


def test_a_trial_excluded_for_a_missing_snapshot_is_replayed_once_the_snapshot_exists(tmp_path):
    """TRIAL-0103 was recorded as excluded while its snapshot was still
    inside the cluster. Copying the snapshot over did not help: resume
    reused the stale exclusion, so the trial stayed out of the numbers
    with nothing to say why."""
    output_dir = _one_trial(tmp_path)
    _seed(output_dir, "rules_only", {
        "trial_id": "REPLAY-TRIAL-0001-rules_only", "replay_of": {"trial_id": "TRIAL-0001"},
        "excluded": True, "excluded_reason": "no evidence_summary.json in somewhere",
        "scoring": None,
    })
    _write_snapshot(tmp_path, "EVT-0001-v1", MEMORY_SUMMARY)

    (record,) = runner.replay_all(
        tmp_path / "trials", tmp_path, configurations.RULES_ONLY, output_dir=output_dir
    )

    assert record["excluded"] is False
    assert record["scoring"]["outcome"] == "PASS"


def test_a_trial_that_failed_on_the_provider_is_tried_again_on_resume(tmp_path):
    """A request failing is not a result. A laptop that slept mid-call
    recorded 'timed out' for a trial, and every later run kept it."""
    output_dir = _one_trial(tmp_path)
    _write_snapshot(tmp_path, "EVT-0001-v1", MEMORY_SUMMARY)
    runner.replay_all(
        tmp_path / "trials", tmp_path, configurations.LLM_ONLY,
        reasoning_engine=_TimingOutEngine(), output_dir=output_dir,
    )

    engine = _Engine()
    (record,) = runner.replay_all(
        tmp_path / "trials", tmp_path, configurations.LLM_ONLY,
        reasoning_engine=engine, output_dir=output_dir,
    )

    assert engine.calls == 1
    assert record["excluded"] is False


def test_a_trial_that_never_had_a_snapshot_stays_excluded_without_being_retried(tmp_path):
    """Six live trials abstained and so never froze a snapshot. That is
    permanent, and re-deciding it on every run would only repeat it."""
    abstained = {**MEMORY_TRIAL, "evidence_snapshot_id": None}
    output_dir = _one_trial(tmp_path, abstained)
    marker = {
        "trial_id": "REPLAY-TRIAL-0001-llm_only", "replay_of": {"trial_id": "TRIAL-0001"},
        "excluded": True, "excluded_reason": "TRIAL-0001 has no evidence_snapshot_id -- marker",
        "diagnosis": None, "scoring": None,
    }
    _seed(output_dir, "llm_only", marker)

    (record,) = runner.replay_all(
        tmp_path / "trials", tmp_path, configurations.LLM_ONLY,
        reasoning_engine=_Engine("anthropic", "claude-opus-5"), output_dir=output_dir,
    )

    assert record["excluded_reason"].endswith("marker")


def _scored_by(name, model):
    return {
        "trial_id": "REPLAY-TRIAL-0001-llm_only", "replay_of": {"trial_id": "TRIAL-0001"},
        "excluded": False, "scoring": {"outcome": "PASS"},
        "diagnosis": {"provider": {"name": name, "model": model}},
    }


def test_a_result_from_another_provider_is_never_reused_as_this_providers(tmp_path):
    """Records are named by trial and configuration alone. Without this,
    replaying with Claude into the folder holding the local model's
    results would load those and report them as Claude's -- the whole
    ablation quietly describing the wrong model."""
    output_dir = _one_trial(tmp_path)
    _write_snapshot(tmp_path, "EVT-0001-v1", MEMORY_SUMMARY)
    _seed(output_dir, "llm_only", _scored_by("ollama", "qwen2.5:7b-instruct"))

    try:
        runner.replay_all(
            tmp_path / "trials", tmp_path, configurations.LLM_ONLY,
            reasoning_engine=_Engine("anthropic", "claude-opus-5"), output_dir=output_dir,
        )
        assert False, "expected ProviderMismatch"
    except runner.ProviderMismatch as error:
        message = str(error)
    assert "ollama" in message and "qwen2.5:7b-instruct" in message
    assert "anthropic" in message and "claude-opus-5" in message
    assert "--replay-dir" in message


def test_a_different_model_from_the_same_provider_is_also_not_reused(tmp_path):
    output_dir = _one_trial(tmp_path)
    _write_snapshot(tmp_path, "EVT-0001-v1", MEMORY_SUMMARY)
    _seed(output_dir, "llm_only", _scored_by("ollama", "qwen2.5:7b-instruct"))

    try:
        runner.replay_all(
            tmp_path / "trials", tmp_path, configurations.LLM_ONLY,
            reasoning_engine=_Engine("ollama", "llama3.2:1b"), output_dir=output_dir,
        )
        assert False, "expected ProviderMismatch"
    except runner.ProviderMismatch:
        pass


def test_a_result_from_the_same_provider_and_model_is_reused(tmp_path):
    output_dir = _one_trial(tmp_path)
    _write_snapshot(tmp_path, "EVT-0001-v1", MEMORY_SUMMARY)
    _seed(output_dir, "llm_only", _scored_by("ollama", "qwen2.5:7b-instruct"))
    engine = _Engine("ollama", "qwen2.5:7b-instruct")

    (record,) = runner.replay_all(
        tmp_path / "trials", tmp_path, configurations.LLM_ONLY,
        reasoning_engine=engine, output_dir=output_dir,
    )

    assert engine.calls == 0
    assert record["scoring"]["outcome"] == "PASS"


def test_a_stored_result_that_does_not_say_who_produced_it_is_not_trusted_by_an_llm_run(tmp_path):
    output_dir = _one_trial(tmp_path)
    _write_snapshot(tmp_path, "EVT-0001-v1", MEMORY_SUMMARY)
    unsigned = _scored_by("ollama", "x")
    unsigned["diagnosis"] = {}
    _seed(output_dir, "llm_only", unsigned)

    try:
        runner.replay_all(
            tmp_path / "trials", tmp_path, configurations.LLM_ONLY,
            reasoning_engine=_Engine(), output_dir=output_dir,
        )
        assert False, "expected ProviderMismatch"
    except runner.ProviderMismatch as error:
        assert "does not record" in str(error)


def test_a_write_that_fails_part_way_leaves_the_earlier_record_whole(tmp_path, monkeypatch):
    """The laptop this runs on is shut down daily. A record cut off
    mid-write cannot be parsed, and resume would then fail on it rather
    than carry on from the trials that were done."""
    import pathlib

    _write_snapshot(tmp_path, "EVT-0001-v1", MEMORY_SUMMARY)
    record = runner.replay_trial(MEMORY_TRIAL, tmp_path, configurations.RULES_ONLY)
    out = tmp_path / "out"
    path = runner.write_replay_record(record, out)
    before = path.read_text(encoding="utf-8")

    def _power_cut(self, target):
        raise OSError("power cut")

    monkeypatch.setattr(pathlib.Path, "replace", _power_cut)
    changed = {**record, "scoring": {"outcome": "FAIL"}}
    try:
        runner.write_replay_record(changed, out)
        assert False, "expected the interrupted write to raise"
    except OSError:
        pass

    assert path.read_text(encoding="utf-8") == before
    json.loads(before)


def test_a_finished_write_leaves_no_temporary_file_behind(tmp_path):
    _write_snapshot(tmp_path, "EVT-0001-v1", MEMORY_SUMMARY)
    record = runner.replay_trial(MEMORY_TRIAL, tmp_path, configurations.RULES_ONLY)
    runner.write_replay_record(record, tmp_path / "out")
    assert [p.name for p in (tmp_path / "out").iterdir()] == ["REPLAY-TRIAL-0001-rules_only.json"]


def test_write_replay_record_round_trips_through_json(tmp_path):
    _write_snapshot(tmp_path, "EVT-0001-v1", MEMORY_SUMMARY)
    record = runner.replay_trial(MEMORY_TRIAL, tmp_path, configurations.RULES_ONLY)
    path = runner.write_replay_record(record, tmp_path / "out")
    assert path.exists()
    assert json.loads(path.read_text(encoding="utf-8"))["trial_id"] == record["trial_id"]
