"""Exports the trial data this project has actually accumulated into
instruction-tuning examples for the LLM reasoning stage.

Deliberately not a second, independent way of deciding what the
"right" diagnosis looks like. The user message is built by the exact
same `prompt.build_user_message()` a live reasoning turn uses, and the
target answer's supporting evidence is drawn from the exact same
`correlation.rules.RULES` features the deterministic rule for that
category scores -- so a fine-tuned model trained on this dataset is
being taught to reproduce this project's own grounded reasoning, not
some other notion of it invented for training purposes alone.

Every example format matches OllamaProvider's own wire shape
(OpenAI-style `messages` with a `tool_calls` assistant turn) rather
than Anthropic's content-block shape, since the trained model is
destined to be served locally and read the same way.
"""
from __future__ import annotations

import json
import pathlib
from typing import Any

from incidentgpt.correlation.rules import RULES
from incidentgpt.narrative import headline
import incidentgpt.reasoning.prompt as prompt

from evaluation.replay import loader

# A training target, not a measurement -- there is no model turn to
# self-report a confidence for. 0.85 sits inside "confident but not
# certain", matching the qualitative tone of a rule-grounded answer;
# 0.3 for abstention reflects genuinely low confidence in a positive
# diagnosis (the honest reason for abstaining in the first place).
CONFIRMED_CONFIDENCE = 0.85
ABSTAIN_CONFIDENCE = 0.3


def _evidence_refs_for_category(evidence_summary: dict[str, Any], category: str) -> list[str]:
    """The same features correlation.rules scores this category on --
    citing anything else would be a target the deterministic rule
    itself would not agree grounds this diagnosis."""
    signals = RULES.get(category)
    if signals is None:
        # propose_new: no rule exists for this category by definition,
        # so there is nothing category-specific to key off. Falling
        # back to every feature that carries a real citation is the
        # closest honest approximation -- still real evidence, just
        # not evidence a rule has told us is relevant to this label.
        refs: list[str] = []
        for feature in evidence_summary.values():
            refs.extend((feature or {}).get("evidence_refs") or [])
        return sorted(set(refs))

    refs = []
    for signal in signals:
        for feature_name in signal.features:
            refs.extend((evidence_summary.get(feature_name) or {}).get("evidence_refs") or [])
    return sorted(set(refs))


def _leading_alternative(correlation_result: dict[str, Any] | None, exclude: str | None) -> str | None:
    hypotheses = (correlation_result or {}).get("hypotheses") or []
    ranked = sorted(hypotheses, key=lambda h: h.get("hypothesis_score") or 0, reverse=True)
    for hypothesis in ranked:
        if hypothesis.get("category") != exclude:
            return hypothesis.get("category")
    return None


def build_target(
    ground_truth: dict[str, Any],
    evidence_summary: dict[str, Any],
    correlation_result: dict[str, Any] | None,
) -> dict[str, Any]:
    """The ideal submit_diagnosis call for one trial. Never fabricates
    a citation: a positive diagnosis with nothing real to cite is the
    caller's job to discard, not this function's to paper over."""
    category = ground_truth.get("category")

    if category is None:
        return {
            "decision": "abstain",
            "selected_hypothesis": None,
            "alternative_hypothesis": _leading_alternative(correlation_result, None),
            "supporting_evidence": [],
            "contradictory_evidence": [],
            "reasoning_confidence": ABSTAIN_CONFIDENCE,
            "needs_more_data": True,
            "rationale": "Nothing in the evidence establishes a cause worth naming.",
        }

    decision = (
        "propose_new" if ground_truth.get("taxonomy_status") == "unknown_to_rules" else "confirm_candidate"
    )
    return {
        "decision": decision,
        "selected_hypothesis": category,
        "alternative_hypothesis": _leading_alternative(correlation_result, category),
        "supporting_evidence": _evidence_refs_for_category(evidence_summary, category),
        "contradictory_evidence": [],
        "reasoning_confidence": CONFIRMED_CONFIDENCE,
        "needs_more_data": False,
        "rationale": headline(None, evidence_summary),
    }


def build_example(trial_record: dict[str, Any], snapshots_dir: pathlib.Path) -> dict[str, Any] | None:
    """None when the trial cannot honestly become a training example:
    no snapshot was ever frozen for it, the snapshot is not present
    locally, or the target this trial's own ground truth implies has
    nothing real to cite."""
    snapshot_id = trial_record.get("evidence_snapshot_id")
    if not snapshot_id:
        return None
    try:
        snapshot = loader.load_snapshot(loader.snapshot_path(snapshots_dir, snapshot_id))
    except FileNotFoundError:
        return None

    correlation_result = trial_record.get("correlation_result")
    target = build_target(trial_record["ground_truth"], snapshot.evidence_summary, correlation_result)

    if target["decision"] != "abstain" and not target["supporting_evidence"]:
        return None

    user_message = prompt.build_user_message(snapshot.scope, snapshot.evidence_summary, correlation_result)

    return {
        "messages": [
            {"role": "system", "content": prompt.SYSTEM_PROMPT},
            {"role": "user", "content": user_message},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [{"function": {"name": "submit_diagnosis", "arguments": target}}],
            },
        ],
        "provenance": {
            "trial_id": trial_record["trial_id"],
            "evidence_snapshot_id": snapshot_id,
            "ground_truth": trial_record["ground_truth"],
        },
    }


def export_dataset(trials_dir: pathlib.Path, snapshots_dir: pathlib.Path) -> list[dict[str, Any]]:
    examples = []
    for path in sorted(pathlib.Path(trials_dir).glob("TRIAL-*.json")):
        trial_record = json.loads(path.read_text(encoding="utf-8"))
        example = build_example(trial_record, snapshots_dir)
        if example is not None:
            examples.append(example)
    return examples


def write_dataset(examples: list[dict[str, Any]], output_path: pathlib.Path) -> pathlib.Path:
    output_path = pathlib.Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8") as handle:
        for example in examples:
            handle.write(json.dumps(example) + "\n")
    return output_path
