"""Correlation Engine: runs every registered rule against an evidence
summary and returns ranked hypotheses.

Two deliberate properties from the design:

- A top score below the abstention threshold yields NO_DIAGNOSIS
  rather than a forced weak guess. Abstaining is a legitimate answer,
  and negative-control trials specifically test that the system
  resists diagnosing something merely because it was asked to look.
- The ranked list is kept even when abstaining. Downstream reasoning
  (and the evaluation harness) want to see what was considered, not
  just the verdict.

`correlation_version` is recorded with every result so a trial's
numbers stay attributable to the exact rule set that produced them.
"""
from __future__ import annotations

from typing import Any

from incidentgpt.correlation import rules

# 1.0 -- memory_exhaustion and cpu_throttling only (Phase 6).
# 1.1 -- Phase 11: adds network_latency, dependency_outage and
#        failed_deployment; rebalances failed_deployment's weights; and
#        makes the "without errors" latency signal consult trace
#        evidence rather than log-derived errors alone.
#
# Bumped because trials are only comparable within a version. The rules
# changed materially through Phase 11 while this string stayed at "1.0",
# so trial records claimed one version across genuinely different rule
# sets -- which defeats the point of recording it, since a number could
# no longer be traced back to the rules that produced it.
CORRELATION_VERSION = "1.1"

# Provisional: tuned during development, and to be FROZEN before the
# held-out evaluation set is run. Choosing it after seeing test
# results would invalidate the false-positive and abstention metrics.
ABSTAIN_THRESHOLD = 0.35


def correlate(evidence_summary: dict[str, Any] | None) -> dict[str, Any]:
    summary = evidence_summary or {}

    hypotheses = [
        {"category": category, **rules.score_category(summary, signals)}
        for category, signals in rules.RULES.items()
    ]
    hypotheses.sort(key=lambda hypothesis: hypothesis["hypothesis_score"], reverse=True)

    top_score = hypotheses[0]["hypothesis_score"] if hypotheses else 0.0
    is_candidate = top_score >= ABSTAIN_THRESHOLD

    return {
        "correlation_version": CORRELATION_VERSION,
        "abstain_threshold": ABSTAIN_THRESHOLD,
        "decision": "candidate" if is_candidate else "no_diagnosis",
        # None on abstention so "the system named a category" is never
        # confused with "the system declined to".
        "top_category": hypotheses[0]["category"] if is_candidate and hypotheses else None,
        "top_score": top_score,
        "hypotheses": hypotheses,
    }
