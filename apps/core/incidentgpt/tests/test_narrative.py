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


# --- log grouping ----------------------------------------------------


def test_variable_parts_are_stripped_so_repeats_collapse():
    """Timestamps, ids, addresses and counters make every line unique,
    so one problem repeated a thousand times reads as a thousand
    problems."""
    lines = [
        "2026-09-10T22:45:06.522611Z ERROR connection refused to 10.96.0.10:8000 after 3021ms",
        "2026-09-10T22:45:07.100000Z ERROR connection refused to 10.96.0.11:8000 after 2011ms",
        "2026-09-10T22:45:09.100000Z ERROR connection refused to 10.96.0.12:8000 after 1500ms",
    ]
    groups = narrative.group_log_lines(lines)
    assert len(groups) == 1
    assert groups[0]["count"] == 3
    assert groups[0]["shape"] == "<time> ERROR connection refused to <addr> after <size>"


def test_a_uuid_is_not_shredded_into_separate_numbers():
    """The bare-number rule would turn an id into <n>-<n>-<n>, so the
    more specific patterns have to run first."""
    shape = narrative.normalise_log_line("request 3f2a1b6c-1111-2222-3333-444455556666 ok")
    assert shape == "request <id> ok"


def test_the_example_kept_is_a_real_line_not_the_normalised_shape():
    """A responder needs something they can search for or paste into a
    ticket."""
    lines = ["ERROR pod payment-abc-123 exceeded 64Mi", "ERROR pod payment-xyz-999 exceeded 64Mi"]
    group = narrative.group_log_lines(lines)[0]
    assert group["example"] in lines
    assert "<" not in group["example"]


def test_groups_are_ordered_by_how_often_they_happened():
    lines = ["rare thing"] + ["common thing"] * 5
    groups = narrative.group_log_lines(lines)
    assert [g["count"] for g in groups] == [5, 1]


def test_blank_lines_are_ignored():
    assert narrative.group_log_lines(["", "   ", "\n"]) == []


# --- remaining finding branches --------------------------------------


def test_a_dependency_that_is_slow_is_distinguished_from_one_that_is_failing():
    slow = narrative.findings(
        SCOPE, _summary(downstream_latency_share=0.92, downstream_error_origin=None)
    )
    assert any("waiting on inventory" in line for line in slow)

    failing = narrative.findings(SCOPE, _summary(downstream_error_origin=0.95))
    assert any("failed on an outbound call" in line for line in failing)


def test_a_local_delay_is_named_as_local():
    lines = narrative.findings(SCOPE, _summary(downstream_latency_share=0.08))
    assert any("the delay is inside payment" in line for line in lines)


def test_errors_originating_locally_are_named_as_local():
    lines = narrative.findings(SCOPE, _summary(downstream_error_origin=0.0))
    assert any("in this service's own work" in line for line in lines)


def test_a_rollout_is_described_by_the_images_it_changed_between():
    lines = narrative.findings(
        SCOPE,
        _summary(
            recent_deploy_diff={
                "value": True,
                "evidence_refs": [],
                "detail": {"changed": {"images": {"from": ["app:v1"], "to": ["app:v2"]}}},
            }
        ),
    )
    assert any("app:v1" in line and "app:v2" in line for line in lines)


def test_a_rollout_with_no_image_detail_still_reports_the_change():
    lines = narrative.findings(SCOPE, _summary(recent_deploy_diff=True))
    assert any("deployment spec changed" in line for line in lines)


def test_a_failure_preceding_its_deployment_is_called_out_in_the_findings():
    lines = narrative.findings(SCOPE, _summary(deploy_symptom_lag_seconds=-81.0))
    assert any("unlikely to be the cause" in line for line in lines)


def test_container_start_failures_name_their_reasons():
    lines = narrative.findings(
        SCOPE,
        _summary(
            container_start_failures={
                "value": 5,
                "evidence_refs": [],
                "detail": {"reasons": ["ErrImagePull", "ImagePullBackOff"]},
            }
        ),
    )
    assert any("ErrImagePull" in line and "5 times" in line for line in lines)


def test_a_dependency_failing_alongside_is_reported():
    lines = narrative.findings(SCOPE, _summary(dependency_error_correlation=True))
    assert any("depends on was also failing" in line for line in lines)


def test_flat_latency_is_reported_as_flat_not_omitted():
    lines = narrative.findings(SCOPE, _summary(p99_latency_delta=-0.2))
    assert any("did not rise" in line for line in lines)


# --- headline fallbacks ----------------------------------------------


def test_an_image_that_cannot_be_pulled_leads_the_headline():
    text = narrative.headline(
        SCOPE,
        _summary(
            container_start_failures={
                "value": 3,
                "evidence_refs": [],
                "detail": {"reasons": ["ImagePullBackOff"]},
            }
        ),
    )
    assert "image cannot be pulled" in text


def test_a_start_failure_without_an_image_reason_still_leads():
    text = narrative.headline(
        SCOPE,
        _summary(
            container_start_failures={
                "value": 2,
                "evidence_refs": [],
                "detail": {"reasons": ["CreateContainerConfigError"]},
            }
        ),
    )
    assert "cannot start its container" in text


def test_downstream_failures_lead_the_headline_when_nothing_crashed():
    assert "calls to a service it depends on" in narrative.headline(
        SCOPE, _summary(downstream_error_origin=0.9)
    )


def test_throttling_leads_when_nothing_else_does():
    assert "throttled against its CPU limit" in narrative.headline(
        SCOPE, _summary(cpu_throttled_pct=0.8)
    )


def test_restarts_lead_when_nothing_else_does():
    assert "restarted 3 times" in narrative.headline(SCOPE, _summary(restart_delta=3))


def test_an_investigation_that_found_nothing_says_so():
    assert "nothing clearly wrong" in narrative.headline(SCOPE, _summary())


def test_a_very_large_slowdown_drops_the_decimal():
    lines = narrative.findings(
        SCOPE,
        _summary(
            p99_latency_delta={
                "value": 19.0,
                "evidence_refs": [],
                "detail": {"p99_baseline_ms": 10.0, "p99_incident_ms": 200.0},
            }
        ),
    )
    assert any("20x slower" in line for line in lines)


def test_an_unknown_category_still_produces_readable_text():
    """A category with no plain-language entry must not render its
    internal name raw, nor crash."""
    result = narrative.verdict(
        {"top_category": "some_new_class", "top_score": 0.8, "abstain_threshold": 0.35}
    )
    assert "some new class" in result["summary"]


def test_contradictions_cover_the_remaining_categories():
    assert narrative.contradictions(
        _summary(downstream_error_origin=0.9), {"top_category": "network_latency"}
    )
    assert narrative.contradictions(
        _summary(downstream_error_origin=0.1), {"top_category": "dependency_outage"}
    )
    assert narrative.contradictions(
        _summary(cpu_throttled_pct=0.3), {"top_category": "cpu_throttling"}
    )


def test_rules_mode_narrative_unchanged():
    """Pins the verdict text as it was before the effective-diagnosis seam (ADR-010): in rules mode, the
    default, nothing about it may change."""
    correlation = {"top_category": "memory_exhaustion", "top_score": 0.76, "abstain_threshold": 0.35}
    assert narrative.verdict(correlation) == {
        "decided": True,
        "category": "memory_exhaustion",
        "score": 0.76,
        "summary": (
            "Most likely the service is using more memory than it is allowed. "
            "The evidence scored 0.76, against a 0.35 bar for naming a cause at all."
        ),
        "next_step": "Raise the container's memory limit, or find what is holding memory it should have released.",
    }
    assert narrative.verdict(None) == {
        "decided": False,
        "category": None,
        "score": None,
        "summary": "The evidence was not strong enough to name a cause, so the system did not guess.",
        "next_step": "Read the evidence below and decide by hand.",
    }
    story = narrative.summarise(SCOPE, _summary(oom_killed_count=5), correlation)
    assert list(story) == ["headline", "findings", "verdict", "contradictions"]
    assert story["verdict"] == narrative.verdict(correlation)
