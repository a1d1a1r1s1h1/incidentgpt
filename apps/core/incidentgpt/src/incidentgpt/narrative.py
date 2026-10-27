"""Turns structured evidence into sentences a responder can read.

The evidence summary is precise and unreadable at three in the morning:
`oom_killed_count: 5`, `memory_peak_ratio: 0.9812`,
`downstream_latency_share: 0.9929`. Someone first on an incident needs
to know what broke, what the system saw, and what it thinks -- in that
order, in words.

Deliberately deterministic. Every sentence here derives from a feature
that carries `evidence_refs`, so the prose traces back to the same
records the score did, and it says nothing the evidence does not
support. When the Reasoning Engine is wired into the live pipeline it
adds interpretation on top of this rather than replacing it: a template
cannot hallucinate, and this is the text a responder reads first.

Two rules hold throughout:

- Never state a cause the evidence has not established. The verdict is
  a ranked hypothesis, and where the system abstained the text says so
  plainly instead of presenting the top-ranked guess as an answer.
- Prefer the concrete over the technical. "Killed for using more memory
  than it was allowed" beats "OOMKilled", and a responder who has never
  heard of cgroups still knows what to do about it.
"""
from __future__ import annotations

import re
from typing import Any

from incidentgpt.diagnosis import LABEL_PENDING_EVIDENCE, EffectiveDiagnosis

# What each failure class means in plain terms, and what to do first.
# Kept beside the wording rather than in the rules, because these are
# statements to a person, not inputs to a score.
CATEGORY_PLAIN = {
    "memory_exhaustion": (
        "the service is using more memory than it is allowed",
        "Raise the container's memory limit, or find what is holding memory it "
        "should have released.",
    ),
    "cpu_throttling": (
        "the service is being held back by its CPU limit",
        "Raise the container's CPU limit, or reduce the work each request does.",
    ),
    "network_latency": (
        "a service it depends on is answering slowly",
        "Check the network path to the slow dependency. The dependency itself "
        "looks healthy, so this is about how long the call takes rather than "
        "whether it succeeds.",
    ),
    "dependency_outage": (
        "a service it depends on is failing or unreachable",
        "Fix the dependency, not this service. Restarting the caller will not "
        "help, and it destroys the evidence of what was actually failing.",
    ),
    "failed_deployment": (
        "a recent deployment broke it",
        "Roll back to the previous working version, then investigate the change.",
    ),
}


def _value(summary: dict[str, Any] | None, feature: str) -> Any:
    return ((summary or {}).get(feature) or {}).get("value")


def _detail(summary: dict[str, Any] | None, feature: str) -> dict[str, Any]:
    return ((summary or {}).get(feature) or {}).get("detail") or {}


def _times(count: int) -> str:
    return "once" if count == 1 else f"{count} times"


def _multiplier(delta: float) -> str:
    """A ratio a person can picture.

    `p99_latency_delta` is a fractional change, so 1.97 means requests
    took nearly three times as long. Printing "1.97" invites reading it
    as "about twice" -- wrong in the direction that makes the incident
    sound milder than it was.
    """
    factor = 1.0 + delta
    if factor >= 10:
        return f"{factor:.0f}x slower"
    if factor >= 1.1:
        return f"{factor:.1f}x slower"
    return f"{delta * 100:.0f}% slower"


def headline(scope: dict[str, Any] | None, summary: dict[str, Any] | None) -> str:
    """One line naming the workload and the most legible symptom."""
    workload = (scope or {}).get("deployment") or (scope or {}).get("pod") or "A service"

    oom = _value(summary, "oom_killed_count") or 0
    if oom:
        return f"{workload} was killed {_times(int(oom))} for using too much memory"

    start_failures = _value(summary, "container_start_failures") or 0
    if start_failures:
        reasons = _detail(summary, "container_start_failures").get("reasons") or []
        if any(reason.startswith(("ImagePull", "ErrImagePull")) for reason in reasons):
            return f"{workload} cannot start because its container image cannot be pulled"
        return f"{workload} cannot start its container"

    origin = _value(summary, "downstream_error_origin")
    if origin is not None and origin > 0.5:
        return f"{workload} is failing on calls to a service it depends on"

    latency = _value(summary, "p99_latency_delta")
    if latency is not None and latency > 0.25:
        return f"{workload} is serving requests {_multiplier(latency)} than normal"

    throttled = _value(summary, "cpu_throttled_pct")
    if throttled is not None and throttled > 0.5:
        return f"{workload} is being throttled against its CPU limit"

    restarts = _value(summary, "restart_delta") or 0
    if restarts:
        return f"{workload} restarted {_times(int(restarts))}"

    return f"{workload} was investigated and nothing clearly wrong was found"


def findings(scope: dict[str, Any] | None, summary: dict[str, Any] | None) -> list[str]:
    """Everything the evidence actually establishes, as sentences.

    Only features with a value appear. A feature that came back None
    means the system had no data for it, which is not the same as a
    finding of "normal" and must never read as one.
    """
    lines: list[str] = []
    workload = (scope or {}).get("deployment") or "the service"

    oom = _value(summary, "oom_killed_count") or 0
    if oom:
        lines.append(
            f"The container was killed {_times(int(oom))} for exceeding its memory limit."
        )

    peak = _value(summary, "memory_peak_ratio")
    if peak is not None:
        lines.append(
            f"Memory use reached {peak * 100:.0f}% of the limit the container is allowed."
        )

    restarts = _value(summary, "restart_delta")
    if restarts:
        lines.append(f"It restarted {_times(int(restarts))} during the window.")

    throttled = _value(summary, "cpu_throttled_pct")
    if throttled is not None and throttled > 0.05:
        lines.append(
            f"{throttled * 100:.0f}% of its CPU time slices were throttled -- it wanted "
            "more CPU than its limit allows."
        )

    latency = _value(summary, "p99_latency_delta")
    if latency is not None:
        detail = _detail(summary, "p99_latency_delta")
        baseline = detail.get("p99_baseline_ms")
        incident = detail.get("p99_incident_ms")
        if latency > 0 and baseline and incident:
            lines.append(
                f"The slowest requests went from about {baseline:.0f}ms to "
                f"{incident:.0f}ms -- {_multiplier(latency)}."
            )
        elif latency <= 0:
            lines.append("Request latency did not rise during the window.")

    share = _value(summary, "downstream_latency_share")
    if share is not None:
        downstream = ", ".join((scope or {}).get("downstream_services") or []) or "a dependency"
        if share > 0.5:
            lines.append(
                f"{share * 100:.0f}% of that time was spent waiting on {downstream}, "
                f"not doing work in {workload} itself."
            )
        else:
            lines.append(
                f"Only {share * 100:.0f}% of the time was spent waiting on other "
                f"services, so the delay is inside {workload}."
            )

    origin = _value(summary, "downstream_error_origin")
    if origin is not None:
        if origin > 0.5:
            lines.append(
                f"{origin * 100:.0f}% of failing requests failed on an outbound call "
                "rather than in this service's own work."
            )
        else:
            lines.append(
                "Failing requests failed in this service's own work, not on calls out."
            )

    start_failures = _value(summary, "container_start_failures") or 0
    if start_failures:
        reasons = _detail(summary, "container_start_failures").get("reasons") or []
        because = f" ({', '.join(reasons)})" if reasons else ""
        lines.append(f"The container failed to start {_times(int(start_failures))}{because}.")

    if _value(summary, "recent_deploy_diff"):
        changed = _detail(summary, "recent_deploy_diff").get("changed") or {}
        images = changed.get("images") or {}
        if images.get("from") and images.get("to"):
            lines.append(
                "It was deployed during this window: image changed from "
                f"{', '.join(images['from'])} to {', '.join(images['to'])}."
            )
        else:
            lines.append("Its deployment spec changed during this window.")

    lag = _value(summary, "deploy_symptom_lag_seconds")
    if lag is not None:
        if lag >= 0:
            lines.append(
                f"The first failure appeared {lag:.0f} seconds after that deployment."
            )
        else:
            lines.append(
                f"The trouble started {abs(lag):.0f} seconds before that deployment, "
                "so the deployment is unlikely to be the cause."
            )

    if _value(summary, "dependency_error_correlation"):
        lines.append("A service it depends on was also failing at the same time.")

    errors = _value(summary, "error_rate_delta")
    if errors is not None and errors > 0:
        lines.append("The error rate in its logs rose during the window.")

    return lines


def _ai_verdict(effective: EffectiveDiagnosis) -> dict[str, Any]:
    """The verdict when the AI made the diagnosis (ADR-010): its category and its own reasoning, in the same
    shape as the rules' verdict. An abstention or a cause outside the catalogue is never presented as a
    finding to act on."""
    reasoning = f" The AI's reasoning: {effective.explanation}" if effective.explanation else ""
    by_hand = "Read the evidence below and decide by hand."

    if effective.state == "pending":
        gathering = effective.label == LABEL_PENDING_EVIDENCE
        return {
            "decided": False,
            "category": None,
            "score": None,
            "summary": (
                "The evidence is still being gathered, so there is no diagnosis yet."
                if gathering
                else "The AI is still reasoning about the evidence."
            ),
            "next_step": "Wait for the diagnosis, or read the evidence below.",
        }
    if effective.state == "diagnosed" and effective.category:
        plain, action = CATEGORY_PLAIN.get(
            effective.category, (effective.category.replace("_", " "), "")
        )
        return {
            "decided": True,
            "category": effective.category,
            "score": effective.confidence,
            "summary": f"Most likely {plain}.{reasoning}",
            "next_step": action,
        }
    if effective.state == "proposed":
        cause = (effective.proposed_cause or "a cause").replace("_", " ")
        return {
            "decided": False,
            "category": None,
            "score": effective.confidence,
            "summary": (
                f"The AI suggests {cause}, which is outside the causes this system has a "
                f"remediation for.{reasoning}"
            ),
            "next_step": by_hand,
        }
    return {
        "decided": False,
        "category": None,
        "score": effective.confidence,
        "summary": (
            "The AI looked at the evidence and chose not to name a cause, so the system did not "
            f"guess.{reasoning}"
        ),
        "next_step": by_hand,
    }


def verdict(
    correlation: dict[str, Any] | None, effective: EffectiveDiagnosis | None = None
) -> dict[str, Any]:
    """What the system concluded, and how firmly.

    An abstention is reported as an abstention. Presenting the
    top-ranked hypothesis as the answer when the system declined to name
    one would be the most misleading thing this module could do: a
    responder would act on a guess believing it was a finding.
    """
    if effective is not None and effective.source == "ai":
        return _ai_verdict(effective)

    correlation = correlation or {}
    category = correlation.get("top_category")
    score = correlation.get("top_score")
    threshold = correlation.get("abstain_threshold")

    if not category:
        best = max(
            (correlation.get("hypotheses") or []),
            key=lambda item: item.get("hypothesis_score") or 0.0,
            default=None,
        )
        closest = (best or {}).get("category")
        text = (
            "The evidence was not strong enough to name a cause, so the system "
            "did not guess."
        )
        if closest and (best or {}).get("hypothesis_score"):
            plain = CATEGORY_PLAIN.get(closest, (closest.replace("_", " "), ""))[0]
            text += f" The closest match was {plain}, but not clearly enough to act on."
        return {
            "decided": False,
            "category": None,
            "score": score,
            "summary": text,
            "next_step": "Read the evidence below and decide by hand.",
        }

    plain, action = CATEGORY_PLAIN.get(category, (category.replace("_", " "), ""))
    text = f"Most likely {plain}."
    if score is not None and threshold is not None:
        text += (
            f" The evidence scored {score:.2f}, against a {threshold} bar for naming "
            "a cause at all."
        )
    return {
        "decided": True,
        "category": category,
        "score": score,
        "summary": text,
        "next_step": action,
    }


def contradictions(
    summary: dict[str, Any] | None,
    correlation: dict[str, Any] | None,
    effective: EffectiveDiagnosis | None = None,
) -> list[str]:
    """Evidence that argues against the conclusion.

    A ranked score is a weighted sum, so a category can lead while one
    of its own signals points the other way -- and the prose will then
    quietly contradict its own verdict. On a real incident this read as
    "most likely a recent deployment broke it" directly above "the
    trouble started 81 seconds before that deployment".

    Surfacing the tension is the honest move and the useful one. A
    responder who sees what does not fit can weigh it; one who reads
    only the verdict cannot. This is also how a scoring bug becomes
    visible from the outside rather than from the trial records.
    """
    category = (
        effective.category if effective is not None else (correlation or {}).get("top_category")
    )
    if not category:
        return []

    against: list[str] = []

    if category == "failed_deployment":
        lag = _value(summary, "deploy_symptom_lag_seconds")
        if lag is not None and lag < 0:
            against.append(
                f"The first failure came {abs(lag):.0f} seconds before the deployment, "
                "so the deployment cannot have caused it."
            )
        if not _value(summary, "recent_deploy_diff"):
            against.append("No deployment change was actually observed in the window.")

    if category == "memory_exhaustion":
        if not (_value(summary, "oom_killed_count") or 0):
            against.append("Nothing was actually killed for running out of memory.")
        peak = _value(summary, "memory_peak_ratio")
        if peak is not None and peak < 0.8:
            against.append(
                f"Memory only reached {peak * 100:.0f}% of the limit, well short of it."
            )

    if category == "network_latency":
        origin = _value(summary, "downstream_error_origin")
        if origin is not None and origin > 0.2:
            against.append(
                "Calls to the dependency were failing, not merely slow -- that points "
                "at an outage rather than latency."
            )

    if category == "dependency_outage":
        origin = _value(summary, "downstream_error_origin")
        if origin is not None and origin < 0.3:
            against.append(
                "Failures originated in this service's own work rather than on calls "
                "to a dependency."
            )

    if category == "cpu_throttling":
        throttled = _value(summary, "cpu_throttled_pct")
        if throttled is not None and throttled < 0.5:
            against.append(
                f"Only {throttled * 100:.0f}% of CPU slices were throttled, which is "
                "near this cluster's normal level for a CPU-limited pod."
            )

    return against


def summarise(
    scope: dict[str, Any] | None,
    evidence_summary: dict[str, Any] | None,
    correlation_result: dict[str, Any] | None,
    effective: EffectiveDiagnosis | None = None,
) -> dict[str, Any]:
    return {
        "headline": headline(scope, evidence_summary),
        "findings": findings(scope, evidence_summary),
        "verdict": verdict(correlation_result, effective),
        "contradictions": contradictions(evidence_summary, correlation_result, effective),
    }


# --- logs ------------------------------------------------------------

_NOISE = (
    # Order matters: the more specific patterns run first, so a UUID is
    # not first mangled into <n>-<n>-<n> by the bare-number rule.
    (
        re.compile(
            r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b",
            re.I,
        ),
        "<id>",
    ),
    (re.compile(r"\b[0-9a-f]{16,}\b", re.I), "<id>"),
    (
        re.compile(
            r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}"
            r"(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2})?"
        ),
        "<time>",
    ),
    (re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b"), "<addr>"),
    (re.compile(r"0x[0-9a-f]+", re.I), "<hex>"),
    (re.compile(r"\b\d+(?:\.\d+)?(?:ms|s|us|ns|KB|MB|GB|Mi|Gi)\b", re.I), "<size>"),
    (re.compile(r"\b\d+\b"), "<n>"),
)


def normalise_log_line(line: str) -> str:
    """Strip the parts that differ between otherwise identical lines.

    Timestamps, request ids, addresses and counters make every line
    unique, so a thousand instances of one problem read as a thousand
    problems. Replacing them collapses the log to its distinct shapes,
    which is what a responder is actually looking for.
    """
    text = line.strip()
    for pattern, placeholder in _NOISE:
        text = pattern.sub(placeholder, text)
    return re.sub(r"\s+", " ", text).strip()


def group_log_lines(lines: list[str], limit: int = 8) -> list[dict[str, Any]]:
    """Distinct log shapes, most frequent first, with a real example.

    The example is a verbatim line rather than the normalised form: the
    normalised shape is how lines are grouped, but a responder needs to
    see an actual one to search for it or paste it into a ticket.
    """
    groups: dict[str, dict[str, Any]] = {}
    for line in lines:
        if not line or not line.strip():
            continue
        shape = normalise_log_line(line)
        if not shape:
            continue
        entry = groups.setdefault(shape, {"shape": shape, "count": 0, "example": line.strip()})
        entry["count"] += 1
    ranked = sorted(groups.values(), key=lambda item: -item["count"])
    return ranked[:limit]
