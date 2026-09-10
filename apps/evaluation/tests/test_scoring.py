import pytest

from evaluation.scoring import metrics, trial
from evaluation.scoring.labels import matches_ground_truth, normalize_label


# --- Wilson interval ------------------------------------------------


def test_wilson_interval_matches_known_value():
    # 8/10 at 95%: the standard Wilson bounds, ~0.49 to ~0.943.
    lower, upper = metrics.wilson_interval(8, 10)
    assert lower == pytest.approx(0.4901, abs=1e-3)
    assert upper == pytest.approx(0.9433, abs=1e-3)


def test_wilson_interval_stays_inside_zero_and_one_at_the_extremes():
    """The normal approximation collapses to zero width at 0/N and N/N,
    claiming certainty from a handful of runs. Wilson must not."""
    lower, upper = metrics.wilson_interval(10, 10)
    assert 0.0 < lower < 1.0
    # Exactly 1.0 mathematically; floating point lands a hair short.
    assert upper == pytest.approx(1.0)

    lower, upper = metrics.wilson_interval(0, 10)
    assert lower == pytest.approx(0.0)
    assert 0.0 < upper < 1.0


def test_wilson_interval_with_no_trials_is_maximally_uncertain():
    assert metrics.wilson_interval(0, 0) == (0.0, 1.0)


def test_wilson_interval_rejects_impossible_counts():
    with pytest.raises(ValueError):
        metrics.wilson_interval(11, 10)


def test_summarize_proportion_reports_rate_and_bounds():
    summary = metrics.summarize_proportion(9, 12)
    assert summary.successes == 9
    assert summary.trials == 12
    assert summary.proportion == pytest.approx(0.75)
    assert summary.lower < summary.proportion < summary.upper


# --- label normalization --------------------------------------------


def test_normalize_label_collapses_case_and_separators():
    assert normalize_label("DNS resolution failure") == "dns_resolution_failure"
    assert normalize_label("  memory-exhaustion ") == "memory_exhaustion"
    assert normalize_label("cpu/throttling") == "cpu_throttling"
    assert normalize_label(None) is None


def test_matches_ground_truth_accepts_equivalent_wording():
    assert matches_ground_truth("DNS resolution failure", ["dns_failure", "dns_resolution_failure"])
    assert not matches_ground_truth("memory_exhaustion", ["dns_failure"])
    assert not matches_ground_truth(None, ["dns_failure"])


# --- trial scoring ---------------------------------------------------


def _correlation(decision="candidate", top_category="memory_exhaustion", score=0.76):
    return {"decision": decision, "top_category": top_category, "top_score": score}


def test_correct_diagnosis_passes():
    scored = trial.score_trial("memory_exhaustion", ("memory_exhaustion",), _correlation())
    assert scored["outcome"] == trial.PASS
    assert scored["rca_correct"] is True
    assert scored["abstained"] is False


def test_wrong_diagnosis_fails():
    scored = trial.score_trial(
        "memory_exhaustion", ("memory_exhaustion",), _correlation(top_category="cpu_throttling")
    )
    assert scored["outcome"] == trial.FAIL
    assert scored["rca_correct"] is False
    assert scored["predicted_category"] == "cpu_throttling"


def test_abstention_on_a_real_fault_is_its_own_outcome_not_a_wrong_answer():
    """Declining to diagnose and naming the wrong cause are different
    failures -- one is designed behaviour under weak evidence, the
    other sends an engineer down the wrong path."""
    scored = trial.score_trial(
        "memory_exhaustion",
        ("memory_exhaustion",),
        _correlation(decision="no_diagnosis", top_category=None),
    )
    assert scored["outcome"] == trial.ABSTAINED
    assert scored["rca_correct"] is False
    assert scored["abstained"] is True
    assert scored["false_positive"] is False


def test_negative_control_passes_when_the_system_abstains():
    scored = trial.score_trial(None, (), _correlation(decision="no_diagnosis", top_category=None))
    assert scored["outcome"] == trial.PASS
    assert scored["false_positive"] is False


def test_negative_control_fails_on_a_confident_diagnosis():
    """Diagnosing something on a pod with no injected fault is the
    false positive the negative controls exist to catch."""
    scored = trial.score_trial(None, (), _correlation())
    assert scored["outcome"] == trial.FAIL
    assert scored["false_positive"] is True
    assert scored["predicted_category"] == "memory_exhaustion"


def test_missing_correlation_result_counts_as_abstention():
    scored = trial.score_trial("memory_exhaustion", ("memory_exhaustion",), None)
    assert scored["outcome"] == trial.ABSTAINED


def test_a_fault_nobody_detected_is_not_scored_as_an_abstention():
    """A fault that opened no incident never reached the correlation
    engine, so calling it an abstention credits the system with
    judgement it never exercised. The unknown-fault trial recorded
    exactly this: a DNS partition ran for five minutes, nothing was
    detected, and the result was filed as an abstention -- which is the
    very behaviour that trial exists to look for."""
    scored = trial.score_trial("dns_failure", ("dns_failure",), None, incidents_opened=0)
    assert scored["outcome"] == trial.NO_DETECTION
    assert scored["abstained"] is False
    assert scored["rca_correct"] is False


def test_a_detected_fault_the_engine_declined_is_still_an_abstention():
    scored = trial.score_trial(
        "memory_exhaustion",
        ("memory_exhaustion",),
        _correlation(decision="no_diagnosis", top_category=None),
        incidents_opened=1,
    )
    assert scored["outcome"] == trial.ABSTAINED
    assert scored["abstained"] is True


def test_a_negative_control_opening_no_incident_is_not_a_detection_failure():
    """Nothing was injected, so there is nothing to detect -- the
    NO_DETECTION outcome only applies where ground truth says a fault
    was present."""
    scored = trial.score_trial(None, (), None, incidents_opened=0)
    assert scored["outcome"] == trial.PASS
    assert scored["false_positive"] is False
