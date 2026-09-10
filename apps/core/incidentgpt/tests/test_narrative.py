"""Plain-language incident summaries.

These pin what the prose is allowed to claim. Wording can change; the
two rules cannot -- never state a cause the evidence has not
established, and never let a verdict stand unqualified when the
evidence contradicts it.
"""
from incidentgpt import narrative

SCOPE = {"deployment": "payment", "pod": "payment-abc", "downstream_services": ["inventory"]}


def _summary(**features):
    out = {}
    for name, value in features.items():
        out[name] = value if isinstance(value, dict) else {"value": value, "evidence_refs": []}
    return out


def test_headline_names_the_workload_and_the_symptom_in_plain_words():
    text = narrative.headline(SCOPE, _summary(oom_killed_count=5))
    assert text == "payment was killed 5 times for using too much memory"
    assert "OOMKilled" not in text


def test_a_single_occurrence_reads_as_once():
    assert "killed once" in narrative.headline(SCOPE, _summary(oom_killed_count=1))


def test_latency_is_expressed_as_a_multiplier_not_a_fraction():
    """1.97 invites reading as 'about twice' -- wrong in the direction
    that makes the incident sound milder than it was."""
    lines = narrative.findings(
        SCOPE,
        _summary(
            p99_latency_delta={
                "value": 1.97,
                "evidence_refs": [],
                "detail": {"p99_baseline_ms": 850.0, "p99_incident_ms": 2520.0},
            }
        ),
    )
    assert any("3.0x slower" in line for line in lines)


def test_a_missing_feature_is_not_reported_as_normal():
    """None means no data was available, which is not a finding."""
    lines = narrative.findings(SCOPE, _summary(memory_peak_ratio=None, oom_killed_count=None))
    assert lines == []


def test_an_abstention_is_never_dressed_up_as_an_answer():
    result = narrative.verdict(
        {
            "top_category": None,
            "top_score": 0.28,
            "abstain_threshold": 0.35,
            "hypotheses": [{"category": "cpu_throttling", "hypothesis_score": 0.28}],
        }
    )
    assert result["decided"] is False
    assert "did not guess" in result["summary"]
    assert "not clearly enough to act on" in result["summary"]


def test_a_verdict_carries_what_to_do_next():
    result = narrative.verdict(
        {"top_category": "dependency_outage", "top_score": 0.9, "abstain_threshold": 0.35}
    )
    assert result["decided"] is True
    assert "Fix the dependency, not this service" in result["next_step"]


def test_evidence_against_the_verdict_is_surfaced():
    """The real case: 'most likely a recent deployment broke it' printed
    directly above 'the trouble started 81 seconds before that
    deployment'. A responder who sees what does not fit can weigh it."""
    against = narrative.contradictions(
        _summary(deploy_symptom_lag_seconds=-81.0, recent_deploy_diff=True),
        {"top_category": "failed_deployment"},
    )
    assert any("before the deployment" in line for line in against)


def test_a_consistent_verdict_has_nothing_against_it():
    against = narrative.contradictions(
        _summary(deploy_symptom_lag_seconds=12.0, recent_deploy_diff=True),
        {"top_category": "failed_deployment"},
    )
    assert against == []


def test_a_memory_verdict_without_a_kill_is_flagged():
    against = narrative.contradictions(
        _summary(oom_killed_count=0, memory_peak_ratio=0.55),
        {"top_category": "memory_exhaustion"},
    )
    assert any("Nothing was actually killed" in line for line in against)
    assert any("55%" in line for line in against)


def test_an_abstention_has_no_contradictions_to_report():
    assert narrative.contradictions(_summary(oom_killed_count=0), {"top_category": None}) == []
