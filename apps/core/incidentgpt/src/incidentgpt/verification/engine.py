"""Verification: symptom-specific comparison of the triggering
evidence before and after remediation.

Deliberately not a generic health check. "Is the service healthy" and
"did the thing that triggered this incident go away" are different
questions -- a service can look healthy again for reasons that have
nothing to do with the remediation that was just applied, and a
generic check cannot tell those apart. Comparing the same evidence
feature the Correlation Engine scored the diagnosis on, before and
after, can.

`remediation_verified` is the only field this module produces.
`diagnosis_verified` is a separate concept entirely -- for Chaos Mesh
trials it comes from the injected ground truth, for organically
observed incidents it requires explicit engineer validation -- and is
never set here. A restart clears many conditions besides the one that
was diagnosed; a cleared symptom is evidence the remediation worked,
not evidence the diagnosis was right.
"""
from __future__ import annotations

from typing import Any, Callable

from incidentgpt.correlation.rules import feature_value
from incidentgpt.triage import INFRASTRUCTURE_ALERTS

# Same bound _cpu_throttling() in the Correlation Engine treats as the
# line between routine, limit-induced throttling and an actual root
# cause. Reused rather than a second number, so "recovered" means
# exactly "back to what would not have been diagnosed in the first
# place" -- not a new, independently chosen target.
CPU_THROTTLE_RECOVERY_BOUND = 0.50


def _recovered_memory_exhaustion(post: dict[str, Any]) -> bool:
    return not (feature_value(post, "oom_killed_count") or 0) > 0


def _recovered_cpu_throttling(post: dict[str, Any]) -> bool:
    return (feature_value(post, "cpu_throttled_pct") or 0.0) < CPU_THROTTLE_RECOVERY_BOUND


def _recovered_failed_deployment(post: dict[str, Any]) -> bool:
    return not (feature_value(post, "container_start_failures") or 0) > 0


# Only the three categories the Remediation Planner ever proposes an
# action for have a check here. network_latency and dependency_outage
# are absent on purpose, not by oversight -- see the fail-closed
# handling in verify_remediation() below.
SYMPTOM_RECOVERY: dict[str, Callable[[dict[str, Any]], bool]] = {
    "memory_exhaustion": _recovered_memory_exhaustion,
    "cpu_throttling": _recovered_cpu_throttling,
    "failed_deployment": _recovered_failed_deployment,
}


def _new_critical_alerts(
    pre_alerts: list[dict[str, Any]] | None, post_alerts: list[dict[str, Any]] | None
) -> list[str]:
    """Alerts present after remediation that were not present before,
    excluding the ones the triage console already treats as never
    user-facing. Reusing INFRASTRUCTURE_ALERTS here rather than
    redefining it keeps the two views from silently drifting apart on
    what counts as "infrastructure noise"."""
    pre_names = {alert.get("name") for alert in (pre_alerts or [])}
    post_names = {
        alert.get("name")
        for alert in (post_alerts or [])
        if alert.get("name") not in INFRASTRUCTURE_ALERTS
    }
    return sorted(name for name in (post_names - pre_names) if name)


def verify_remediation(
    category: str | None,
    pre_evidence_summary: dict[str, Any] | None,
    post_evidence_summary: dict[str, Any] | None,
    *,
    pre_alerts: list[dict[str, Any]] | None = None,
    post_alerts: list[dict[str, Any]] | None = None,
    verification_window_seconds: int,
) -> dict[str, Any]:
    """Never raises. A category with no defined check fails closed --
    "not verified", never a guess -- rather than reporting success it
    has no basis for."""
    recovery_check = SYMPTOM_RECOVERY.get(category or "")
    new_alerts = _new_critical_alerts(pre_alerts, post_alerts)

    if recovery_check is None:
        return {
            "remediation_verified": False,
            "trigger_signal_recovered": None,
            "new_critical_alerts": new_alerts,
            "verification_window_seconds": verification_window_seconds,
            "reason": f"no verification check is defined for category '{category}'",
        }

    recovered = recovery_check(post_evidence_summary or {})

    reason = None
    if not recovered:
        reason = "the triggering signal had not recovered by the end of the verification window"
    elif new_alerts:
        reason = f"remediation introduced new critical alert(s): {', '.join(new_alerts)}"

    return {
        "remediation_verified": recovered and not new_alerts,
        "trigger_signal_recovered": recovered,
        "new_critical_alerts": new_alerts,
        "verification_window_seconds": verification_window_seconds,
        "reason": reason,
    }
