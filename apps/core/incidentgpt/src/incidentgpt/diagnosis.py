"""The effective diagnosis (ADR-010): the one place that decides what "the diagnosis" is.

Two producers can name a cause for an incident: the deterministic rules (`correlation_result`) and, when
the AI makes the diagnosis, a model (`incidents.diagnosis`). Everything that shows, plans from, verifies
against or scores "the diagnosis" asks this module, so the console, the API, the planner and the harness
cannot disagree about it.

    INCIDENTGPT_DIAGNOSIS_MODE=ai   the AI's decision is the diagnosis; the rules are its input and fallback
    anything else (the default)     rules, exactly as before

An AI record already written is honoured in either mode, so turning the mode back to `rules` (the kill
switch) never rewrites what the AI decided. An AI abstention is an abstention: it is not a reason to fall
back to the rules, only a failure, an ungrounded answer or a missing answer is.

Pure: no database, no model, no clock.
"""
from __future__ import annotations

import dataclasses
import os
from collections.abc import Mapping
from typing import Any, Literal

MODE_ENV = "INCIDENTGPT_DIAGNOSIS_MODE"
CONVERGED_TICKS = 4
AI_ANSWER_DEADLINE_SECONDS = 120

LABEL_RULES = "rules"
LABEL_AI = "AI diagnosis"
LABEL_AI_PROPOSES = "AI proposes"
LABEL_AI_ABSTAINED = "AI abstained"
LABEL_FALLBACK_UNAVAILABLE = "rules (AI unavailable)"
LABEL_FALLBACK_UNGROUNDED = "rules (AI answer ungrounded)"
LABEL_FALLBACK_NOT_RUN = "rules (AI did not run)"
LABEL_PENDING_AI = "the AI is reasoning"
LABEL_PENDING_EVIDENCE = "gathering evidence"

State = Literal["pending", "diagnosed", "proposed", "abstained"]
Source = Literal["rules", "ai"]
# ai_failed: the model errored twice. ungrounded: its answer failed the grounding check. timeout: nobody
# answered in time. not_run: the incident predates the AI being switched on (or its lookback), so no AI
# was ever going to look at it.
FallbackReason = Literal["ai_failed", "ungrounded", "timeout", "not_run"]
_FALLBACK_REASONS: tuple[FallbackReason, ...] = ("ai_failed", "ungrounded", "timeout", "not_run")


@dataclasses.dataclass(frozen=True)
class EffectiveDiagnosis:
    state: State
    source: Source
    label: str
    # The category the planner can act on: set only when `state == "diagnosed"`.
    category: str | None = None
    # A cause the AI proposed that is outside the taxonomy: shown, never planned from.
    proposed_cause: str | None = None
    explanation: str | None = None
    confidence: float | None = None
    model: str | None = None  # "provider:model"
    grounded: bool | None = None
    fallback_reason: FallbackReason | None = None
    similar_cases: tuple[str, ...] = ()
    cases_unavailable: str | None = None
    generated_at: str | None = None
    # What the incident memory offered the model (ADR-011): `offered` case ids, `unavailable`, `as_of`,
    # `available`. None for the rules' diagnosis and for a record from before the memory existed.
    cases: dict[str, Any] | None = None


def diagnosis_mode(env: Mapping[str, str] | None = None) -> Literal["rules", "ai"]:
    """`ai` only when the variable is exactly `ai`: a typo is rules, never a half-enabled AI mode."""
    env = os.environ if env is None else env
    return "ai" if env.get(MODE_ENV) == "ai" else "rules"


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _from_rules(
    correlation: Mapping[str, Any] | None,
    *,
    label: str = LABEL_RULES,
    fallback_reason: FallbackReason | None = None,
) -> EffectiveDiagnosis:
    if not correlation:
        return EffectiveDiagnosis("pending", "rules", label, fallback_reason=fallback_reason)
    category = _text(correlation.get("top_category"))
    state: State = "diagnosed" if category else "abstained"
    return EffectiveDiagnosis(state, "rules", label, category=category, fallback_reason=fallback_reason)


def _fallback_label(reason: FallbackReason) -> str:
    if reason == "ungrounded":
        return LABEL_FALLBACK_UNGROUNDED
    return LABEL_FALLBACK_NOT_RUN if reason == "not_run" else LABEL_FALLBACK_UNAVAILABLE


# Why an incident has no AI run to show. Each text is a reason the backend itself recorded
# (`fallback_reason`), never a guess. Rules mode is not here: there the AI really is not enabled, and the
# console's "not enabled" is the true statement.
_NO_RUN_TEXT: dict[FallbackReason, str] = {
    "not_run": "the AI did not run for this incident",
    "timeout": "the AI did not answer in time",
    "ai_failed": "the AI call failed",
    "ungrounded": "the AI's answer was not used",
}


def no_run(eff: EffectiveDiagnosis) -> tuple[Literal["pending", "unavailable"], str] | None:
    """What the retrieval and LLM stages say when no run of them is recorded for this incident.

    `(status, text)` when the AI is in charge of the diagnosis and the record says why there is no run: it
    is still working (its own label, as is) or it fell back for a recorded reason. None in rules mode, where
    the AI is simply not enabled and "not wired" is the true statement. Both stages are wired in `ai` mode,
    so saying they are not there would be false.
    """
    if eff.fallback_reason:
        return "unavailable", _NO_RUN_TEXT[eff.fallback_reason]
    if eff.state == "pending" and eff.label != LABEL_RULES:
        return "pending", eff.label
    return None


def confidence_note(state: Any, source: Any, label: Any) -> str | None:
    """Why there is no confidence number to show, in the diagnosis's own words; None in rules mode.

    Takes the three fields a list row carries as well as an `EffectiveDiagnosis` has, and tolerates a row
    that lacks them. The label already says who decided and why not the AI ("the AI is reasoning", "rules
    (AI did not run)", "AI abstained"), so it is used as is; an answer from the AI with no number says that.
    In rules mode there is nothing to add: the console says the LLM is not enabled, which is true there.
    """
    if not isinstance(label, str) or not label:
        return None
    if source == "ai" and state in ("diagnosed", "proposed"):
        return "confidence not reported"
    return None if label == LABEL_RULES else label


def _from_ai_record(ai: Any, correlation: Mapping[str, Any] | None) -> EffectiveDiagnosis:
    record: Mapping[str, Any] = ai if isinstance(ai, Mapping) else {}
    status = record.get("status")

    if status == "fallback":
        reason: FallbackReason = (
            record["fallback_reason"] if record.get("fallback_reason") in _FALLBACK_REASONS else "ai_failed"
        )
        category = _text(record.get("category"))
        state: State = "diagnosed" if category else "abstained"
        return EffectiveDiagnosis(
            state, "rules", _fallback_label(reason), category=category, fallback_reason=reason
        )

    category = _text(record.get("category"))
    cause = _text(record.get("proposed_cause"))
    shared: dict[str, Any] = {
        "explanation": _text(record.get("rationale")),
        "confidence": _number(record.get("confidence")),
        "model": (
            f"{record['provider']}:{record['model']}"
            if _text(record.get("provider")) and _text(record.get("model"))
            else None
        ),
        "grounded": record["grounded"] if isinstance(record.get("grounded"), bool) else None,
        "similar_cases": tuple(str(case) for case in record.get("similar_cases") or ()),
        "cases_unavailable": _text(record.get("cases_unavailable")),
        "generated_at": _text(record.get("generated_at")),
        "cases": dict(record["cases"]) if isinstance(record.get("cases"), Mapping) else None,
    }
    if status == "diagnosed" and category:
        return EffectiveDiagnosis("diagnosed", "ai", LABEL_AI, category=category, **shared)
    if status == "proposed" and cause:
        return EffectiveDiagnosis("proposed", "ai", LABEL_AI_PROPOSES, proposed_cause=cause, **shared)
    if status == "abstained":
        return EffectiveDiagnosis("abstained", "ai", LABEL_AI_ABSTAINED, **shared)

    # A record this code cannot read (a future schema, a bad write) must not take a page down or leave an
    # incident stuck: it is the same as the AI having failed.
    return _from_rules(correlation, label=LABEL_FALLBACK_UNAVAILABLE, fallback_reason="ai_failed")


def effective_diagnosis(
    *,
    mode: str,
    ai: Mapping[str, Any] | None,
    correlation: Mapping[str, Any] | None,
    converged: bool,
) -> EffectiveDiagnosis:
    if ai is not None:
        return _from_ai_record(ai, correlation)
    if mode == "ai":
        return EffectiveDiagnosis(
            "pending", "ai", LABEL_PENDING_AI if converged else LABEL_PENDING_EVIDENCE
        )
    return _from_rules(correlation)


def from_incident(incident: Mapping[str, Any], *, mode: str | None = None) -> EffectiveDiagnosis:
    """From a full incident record (`detector.repository.get_incident`)."""
    return effective_diagnosis(
        mode=mode if mode is not None else diagnosis_mode(),
        ai=incident.get("diagnosis"),
        correlation=incident.get("correlation_result"),
        converged=(incident.get("enrichment_ticks") or 0) >= CONVERGED_TICKS,
    )


def from_row(row: Mapping[str, Any], *, mode: str | None = None) -> EffectiveDiagnosis:
    """From a list row (`detector.repository.list_incidents`), which carries the rules' conclusion as
    two columns instead of the whole `correlation_result`."""
    decision = row.get("decision")
    # Rows from before the raw columns existed carry only the `diagnosis` alias (the rules' category).
    rules_category = row["rules_category"] if "rules_category" in row else row.get("diagnosis")
    correlation = {"top_category": rules_category, "decision": decision} if decision else None
    return effective_diagnosis(
        mode=mode if mode is not None else diagnosis_mode(),
        ai=row.get("ai_diagnosis"),
        correlation=correlation,
        converged=(row.get("enrichment_ticks") or 0) >= CONVERGED_TICKS,
    )


def prediction_of(eff: EffectiveDiagnosis) -> dict[str, Any]:
    """The effective diagnosis in the shape `score_trial` reads (the replay's `_from_diagnosis` scores a
    `propose_new` the same way: the proposed cause is the predicted category)."""
    if eff.state == "diagnosed":
        return {"decision": "candidate", "top_category": eff.category}
    if eff.state == "proposed":
        return {"decision": "candidate", "top_category": eff.proposed_cause}
    return {"decision": "no_diagnosis", "top_category": None}
