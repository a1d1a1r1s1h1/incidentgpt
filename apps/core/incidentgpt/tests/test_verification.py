"""Specifies Verification: symptom-specific comparison of the
triggering evidence before and after remediation.

Two things the design spec insists on, both covered here:

- `remediation_verified` and `diagnosis_verified` are separate fields
  and this module only ever produces the former -- a restart clearing
  the symptom does not retroactively prove the diagnosis was right,
  since a restart clears many unrelated conditions too.
- The negative case: the original symptom improving is not sufficient.
  If a new critical symptom appeared, verification fails even though
  the trigger signal itself recovered -- otherwise a remediation could
  "fix" latency by taking the service offline and still be recorded as
  successful.
"""
from __future__ import annotations

from incidentgpt.verification import engine


def _summary(**features):
    return {name: {"value": value, "evidence_refs": []} for name, value in features.items()}


# --- memory_exhaustion -----------------------------------------------

def test_memory_exhaustion_is_verified_when_no_further_oom_kill_occurs():
    result = engine.verify_remediation(
        "memory_exhaustion",
        pre_evidence_summary=_summary(oom_killed_count=2),
        post_evidence_summary=_summary(oom_killed_count=0),
        verification_window_seconds=120,
    )
    assert result["trigger_signal_recovered"] is True
    assert result["remediation_verified"] is True


def test_memory_exhaustion_is_not_verified_if_the_pod_is_oom_killed_again():
    result = engine.verify_remediation(
        "memory_exhaustion",
        pre_evidence_summary=_summary(oom_killed_count=2),
        post_evidence_summary=_summary(oom_killed_count=1),
        verification_window_seconds=120,
    )
    assert result["trigger_signal_recovered"] is False
    assert result["remediation_verified"] is False


# --- cpu_throttling -----------------------------------------------

def test_cpu_throttling_is_verified_once_back_under_the_routine_baseline():
    """0.50 is the same bound the correlation rule itself treats as
    routine, healthy throttling rather than a root cause -- reused
    here rather than a second number that could drift from it."""
    result = engine.verify_remediation(
        "cpu_throttling",
        pre_evidence_summary=_summary(cpu_throttled_pct=0.93),
        post_evidence_summary=_summary(cpu_throttled_pct=0.31),
        verification_window_seconds=120,
    )
    assert result["remediation_verified"] is True


def test_cpu_throttling_still_above_baseline_is_not_verified():
    result = engine.verify_remediation(
        "cpu_throttling",
        pre_evidence_summary=_summary(cpu_throttled_pct=0.93),
        post_evidence_summary=_summary(cpu_throttled_pct=0.71),
        verification_window_seconds=120,
    )
    assert result["remediation_verified"] is False


# --- failed_deployment -----------------------------------------------

def test_failed_deployment_is_verified_once_containers_start_cleanly():
    result = engine.verify_remediation(
        "failed_deployment",
        pre_evidence_summary=_summary(container_start_failures=3),
        post_evidence_summary=_summary(container_start_failures=0),
        verification_window_seconds=120,
    )
    assert result["remediation_verified"] is True


# --- the negative case: recovered symptom, new problem -----------------------------------------------

def test_a_recovered_symptom_with_a_new_critical_alert_is_not_verified():
    """This is the case the design spec calls out by name: fixing the
    triggering symptom while breaking something else must not read as
    success."""
    result = engine.verify_remediation(
        "memory_exhaustion",
        pre_evidence_summary=_summary(oom_killed_count=2),
        post_evidence_summary=_summary(oom_killed_count=0),
        pre_alerts=[],
        post_alerts=[{"name": "HighErrorRate", "job": "checkout", "family": "dependency_outage"}],
        verification_window_seconds=120,
    )
    assert result["trigger_signal_recovered"] is True
    assert result["remediation_verified"] is False
    assert "HighErrorRate" in result["new_critical_alerts"]


def test_an_alert_that_was_already_firing_before_remediation_is_not_new():
    result = engine.verify_remediation(
        "memory_exhaustion",
        pre_evidence_summary=_summary(oom_killed_count=2),
        post_evidence_summary=_summary(oom_killed_count=0),
        pre_alerts=[{"name": "HighErrorRate", "job": "checkout", "family": "x"}],
        post_alerts=[{"name": "HighErrorRate", "job": "checkout", "family": "x"}],
        verification_window_seconds=120,
    )
    assert result["remediation_verified"] is True
    assert result["new_critical_alerts"] == []


def test_infrastructure_alerts_never_count_as_a_new_critical_symptom():
    """InfoInhibitor firing is not evidence remediation broke
    anything -- treating it as a new critical alert would repeat the
    exact mistake the triage console's own health check had to fix."""
    result = engine.verify_remediation(
        "memory_exhaustion",
        pre_evidence_summary=_summary(oom_killed_count=2),
        post_evidence_summary=_summary(oom_killed_count=0),
        pre_alerts=[],
        post_alerts=[{"name": "InfoInhibitor", "job": "", "family": ""}],
        verification_window_seconds=120,
    )
    assert result["remediation_verified"] is True


# --- categories with no defined check -----------------------------------------------

def test_a_category_with_no_verification_check_is_not_silently_verified():
    """network_latency and dependency_outage never reach this module in
    practice (the Planner proposes no action for them) -- but if one
    ever does, the fail-closed answer is 'not verified', not a guess."""
    result = engine.verify_remediation(
        "network_latency",
        pre_evidence_summary=_summary(),
        post_evidence_summary=_summary(),
        verification_window_seconds=120,
    )
    assert result["remediation_verified"] is False
    assert result["reason"]


# --- shape -----------------------------------------------------

def test_the_verification_window_is_recorded_on_the_result():
    result = engine.verify_remediation(
        "memory_exhaustion",
        pre_evidence_summary=_summary(oom_killed_count=1),
        post_evidence_summary=_summary(oom_killed_count=0),
        verification_window_seconds=180,
    )
    assert result["verification_window_seconds"] == 180


def test_diagnosis_verified_is_never_a_field_this_module_produces():
    """Keeps the two concepts from accidentally merging back together
    at the one place they are compared."""
    result = engine.verify_remediation(
        "memory_exhaustion",
        pre_evidence_summary=_summary(oom_killed_count=1),
        post_evidence_summary=_summary(oom_killed_count=0),
        verification_window_seconds=120,
    )
    assert "diagnosis_verified" not in result
