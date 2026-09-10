from incidentgpt.correlation import engine, rules


def _summary(**features):
    """Builds an evidence summary from feature -> (value, refs) pairs."""
    return {
        name: {"value": value, "evidence_refs": list(refs)}
        for name, (value, refs) in features.items()
    }


def _score(category, summary):
    return rules.score_category(summary, rules.RULES[category])["hypothesis_score"]


# --- memory_exhaustion (Phase 6.1) ---------------------------------


def test_memory_exhaustion_clear_positive_scores_high():
    summary = _summary(
        oom_killed_count=(4, ["k8s_resource_event:1"]),
        memory_peak_ratio=(0.98, ["prometheus:memory_ratio"]),
        restart_delta=(3, ["k8s_resource_event:2"]),
    )
    assert _score("memory_exhaustion", summary) >= 0.95


def test_memory_exhaustion_clear_negative_scores_zero():
    summary = _summary(
        oom_killed_count=(0, []),
        memory_peak_ratio=(0.31, ["prometheus:memory_ratio"]),
        restart_delta=(0, []),
    )
    assert _score("memory_exhaustion", summary) == 0.0


def test_memory_exhaustion_borderline_lands_between():
    """Elevated memory and a single restart, but nothing was OOMKilled:
    real signal, not enough for a diagnosis."""
    summary = _summary(
        oom_killed_count=(0, []),
        memory_peak_ratio=(0.85, ["prometheus:memory_ratio"]),
        restart_delta=(1, ["k8s_resource_event:2"]),
    )
    score = _score("memory_exhaustion", summary)
    assert 0.15 < score < 0.45
    assert score < engine.ABSTAIN_THRESHOLD


def test_memory_exhaustion_carries_supporting_refs():
    summary = _summary(
        oom_killed_count=(2, ["k8s_resource_event:1"]),
        memory_peak_ratio=(0.99, ["prometheus:memory_ratio"]),
        restart_delta=(0, []),
    )
    scored = rules.score_category(summary, rules.RULES["memory_exhaustion"])
    assert scored["supporting_evidence_refs"] == [
        "k8s_resource_event:1",
        "prometheus:memory_ratio",
    ]
    assert {signal["name"] for signal in scored["signals"]} == {"oom_killed", "memory_pressure"}


# --- cpu_throttling (Phase 6.2) ------------------------------------


def test_cpu_throttling_clear_positive_scores_high():
    summary = _summary(
        cpu_throttled_pct=(0.95, ["prometheus:cpu_throttled_pct"]),
        cpu_usage_ratio=(0.99, ["prometheus:cpu_usage_ratio"]),
        p99_latency_delta=(1.4, ["tempo:abc"]),
        error_rate_delta=(None, []),
    )
    assert _score("cpu_throttling", summary) >= 0.95


def test_healthy_but_cpu_limited_pod_does_not_reach_a_diagnosis():
    """Regression: the demo pods run on a tight 250m limit, so a
    healthy pod already throttles ~0.29-0.39. That scored 0.36 and
    crossed the abstention threshold before the ramp was recalibrated
    -- a false positive on what is simply a CPU-limited pod."""
    healthy_but_throttled = _summary(
        oom_killed_count=(0, []),
        memory_peak_ratio=(0.69, ["prometheus:memory_ratio"]),
        restart_delta=(0, []),
        cpu_throttled_pct=(0.39, ["prometheus:cpu_throttled_pct"]),
        cpu_usage_ratio=(0.06, []),
    )
    assert _score("cpu_throttling", healthy_but_throttled) == 0.0
    assert engine.correlate(healthy_but_throttled)["decision"] == "no_diagnosis"


def test_cpu_throttling_clear_negative_scores_zero():
    summary = _summary(
        cpu_throttled_pct=(0.01, []),
        cpu_usage_ratio=(0.08, []),
        p99_latency_delta=(None, []),
        error_rate_delta=(None, []),
    )
    assert _score("cpu_throttling", summary) == 0.0


def test_cpu_throttling_borderline_lands_between():
    summary = _summary(
        cpu_throttled_pct=(0.65, ["prometheus:cpu_throttled_pct"]),
        cpu_usage_ratio=(0.06, []),
        p99_latency_delta=(None, []),
        error_rate_delta=(None, []),
    )
    score = _score("cpu_throttling", summary)
    assert 0.15 < score < 0.45


def test_latency_signal_suppressed_when_errors_spike_too():
    """Latency *with* an error spike looks like failure, not
    throttling -- the design's signature is latency without errors."""
    throttling_only = _summary(
        cpu_throttled_pct=(0.0, []),
        cpu_usage_ratio=(0.0, []),
        p99_latency_delta=(2.0, ["tempo:abc"]),
        error_rate_delta=(None, []),
    )
    with_errors = _summary(
        cpu_throttled_pct=(0.0, []),
        cpu_usage_ratio=(0.0, []),
        p99_latency_delta=(2.0, ["tempo:abc"]),
        error_rate_delta=(3.0, ["loki:demo"]),
    )
    assert _score("cpu_throttling", throttling_only) > 0
    assert _score("cpu_throttling", with_errors) == 0.0


# --- engine ranking and abstention (Phase 6.3) ---------------------


def test_engine_ranks_memory_above_cpu_for_an_oom_incident():
    summary = _summary(
        oom_killed_count=(5, ["k8s_resource_event:1"]),
        memory_peak_ratio=(0.82, ["prometheus:memory_ratio"]),
        restart_delta=(2, ["k8s_resource_event:2"]),
        cpu_throttled_pct=(0.30, ["prometheus:cpu_throttled_pct"]),
        cpu_usage_ratio=(0.06, []),
        p99_latency_delta=(None, []),
        error_rate_delta=(None, []),
    )
    result = engine.correlate(summary)
    ranked = [h["category"] for h in result["hypotheses"]]
    assert ranked[:2] == ["memory_exhaustion", "cpu_throttling"]
    # Every registered category is ranked, including ones with no
    # evidence -- a category missing from the list would be
    # indistinguishable from one that scored zero.
    assert set(ranked) == set(rules.RULES)
    assert result["decision"] == "candidate"
    assert result["top_category"] == "memory_exhaustion"
    assert result["correlation_version"] == engine.CORRELATION_VERSION


def test_engine_abstains_below_threshold_but_keeps_the_ranking():
    quiet = _summary(
        oom_killed_count=(0, []),
        memory_peak_ratio=(0.62, ["prometheus:memory_ratio"]),
        restart_delta=(0, []),
        cpu_throttled_pct=(0.05, []),
        cpu_usage_ratio=(0.04, []),
    )
    result = engine.correlate(quiet)
    assert result["decision"] == "no_diagnosis"
    # The named category must be absent so "declined to diagnose" can
    # never be read as "diagnosed the top-ranked category".
    assert result["top_category"] is None
    assert len(result["hypotheses"]) == len(rules.RULES)


def test_engine_handles_empty_summary():
    result = engine.correlate(None)
    assert result["decision"] == "no_diagnosis"
    assert result["top_score"] == 0.0


def test_ranking_updates_when_evidence_changes_between_ticks():
    """Phase 6.3: correlation re-runs each enrichment tick, so a
    hypothesis that only becomes visible later must be able to take
    the lead."""
    tick_one = _summary(
        oom_killed_count=(0, []),
        memory_peak_ratio=(0.70, []),
        restart_delta=(0, []),
        cpu_throttled_pct=(0.85, ["prometheus:cpu_throttled_pct"]),
        cpu_usage_ratio=(0.92, ["prometheus:cpu_usage_ratio"]),
    )
    tick_two = _summary(
        oom_killed_count=(3, ["k8s_resource_event:9"]),
        memory_peak_ratio=(0.97, ["prometheus:memory_ratio"]),
        restart_delta=(3, ["k8s_resource_event:10"]),
        cpu_throttled_pct=(0.85, ["prometheus:cpu_throttled_pct"]),
        cpu_usage_ratio=(0.92, ["prometheus:cpu_usage_ratio"]),
    )

    first = engine.correlate(tick_one)
    second = engine.correlate(tick_two)

    assert first["top_category"] == "cpu_throttling"
    assert second["top_category"] == "memory_exhaustion"
    assert second["top_score"] > first["top_score"]


# --- network_latency (Phase 11) -------------------------------------


def test_network_latency_clear_positive_scores_high():
    summary = _summary(
        p99_latency_delta=(2.5, ["tempo:t1"]),
        error_rate_delta=(None, []),
        downstream_latency_share=(0.92, ["tempo:t1"]),
        downstream_error_origin=(None, []),
    )
    assert _score("network_latency", summary) >= 0.95


def test_network_latency_clear_negative_scores_zero():
    summary = _summary(
        p99_latency_delta=(0.02, ["tempo:t1"]),
        error_rate_delta=(None, []),
        downstream_latency_share=(0.11, ["tempo:t1"]),
        downstream_error_origin=(None, []),
    )
    assert _score("network_latency", summary) == 0.0


def test_network_latency_borderline_lands_between():
    summary = _summary(
        p99_latency_delta=(0.5, ["tempo:t1"]),
        error_rate_delta=(None, []),
        downstream_latency_share=(0.58, ["tempo:t1"]),
        downstream_error_origin=(None, []),
    )
    score = _score("network_latency", summary)
    assert 0.30 < score < 0.70


def test_slow_local_work_does_not_score_as_network_latency():
    """The CPU-throttling shape. Latency is just as high, but the
    service is busy rather than blocked, so the two categories have to
    separate on span shape alone."""
    summary = _summary(
        p99_latency_delta=(2.5, ["tempo:t1"]),
        error_rate_delta=(None, []),
        downstream_latency_share=(0.05, ["tempo:t1"]),
        downstream_error_origin=(None, []),
        cpu_throttled_pct=(0.85, ["prometheus:cpu_throttled_pct"]),
        cpu_usage_ratio=(0.99, ["prometheus:cpu_usage_ratio"]),
    )
    assert _score("cpu_throttling", summary) > _score("network_latency", summary)


# --- dependency_outage (Phase 11) -----------------------------------


def test_dependency_outage_clear_positive_scores_high():
    summary = _summary(
        downstream_error_origin=(0.95, ["tempo:t1"]),
        dependency_error_correlation=(True, ["k8s_resource_event:9"]),
        error_rate_delta=(4.0, ["loki:demo"]),
    )
    assert _score("dependency_outage", summary) >= 0.95


def test_dependency_outage_clear_negative_scores_zero():
    summary = _summary(
        downstream_error_origin=(None, []),
        dependency_error_correlation=(False, []),
        error_rate_delta=(None, []),
    )
    assert _score("dependency_outage", summary) == 0.0


def test_dependency_outage_borderline_lands_between():
    """Errors are up and one downstream pod looks unhappy, but most
    errors still originate at the entry point."""
    summary = _summary(
        downstream_error_origin=(0.45, ["tempo:t1"]),
        dependency_error_correlation=(True, ["k8s_resource_event:9"]),
        error_rate_delta=(0.9, ["loki:demo"]),
    )
    score = _score("dependency_outage", summary)
    assert 0.30 < score < 0.75


def test_a_services_own_errors_do_not_score_as_a_dependency_outage():
    """Same error spike, but the traces show it originating at the
    entry point -- the dependency answered fine."""
    summary = _summary(
        downstream_error_origin=(0.0, ["tempo:t1"]),
        dependency_error_correlation=(False, []),
        error_rate_delta=(4.0, ["loki:demo"]),
    )
    assert _score("dependency_outage", summary) < engine.ABSTAIN_THRESHOLD


def test_a_slow_but_healthy_dependency_reads_as_latency_not_outage():
    """The pair the taxonomy has to keep apart: both put the blame
    downstream, and only whether the dependency still answers
    separates them."""
    summary = _summary(
        p99_latency_delta=(3.0, ["tempo:t1"]),
        error_rate_delta=(None, []),
        downstream_latency_share=(0.90, ["tempo:t1"]),
        downstream_error_origin=(None, []),
        dependency_error_correlation=(False, []),
    )
    assert _score("network_latency", summary) > _score("dependency_outage", summary)

    failing = {
        **summary,
        "downstream_error_origin": {"value": 0.95, "evidence_refs": ["tempo:t1"]},
        "error_rate_delta": {"value": 4.0, "evidence_refs": ["loki:demo"]},
        "dependency_error_correlation": {
            "value": True,
            "evidence_refs": ["k8s_resource_event:9"],
        },
    }
    assert _score("dependency_outage", failing) > _score("network_latency", failing)


# --- failed_deployment (Phase 11) -----------------------------------


def _deploy_summary(lag, start_failures, within_window=True, changed=True):
    return {
        "recent_deploy_diff": {
            "value": changed,
            "evidence_refs": ["k8s_resource_event:1"],
            "detail": {"within_incident_window": within_window},
        },
        "deploy_symptom_lag_seconds": {
            "value": lag,
            "evidence_refs": ["k8s_resource_event:2"],
        },
        "container_start_failures": {
            "value": start_failures,
            "evidence_refs": ["k8s_resource_event:3"],
        },
    }


def test_failed_deployment_clear_positive_scores_high():
    assert _score("failed_deployment", _deploy_summary(20, 3)) >= 0.95


def test_failed_deployment_clear_negative_scores_zero():
    assert _score("failed_deployment", _deploy_summary(None, 0, changed=False)) == 0.0


def test_failed_deployment_borderline_lands_between():
    """A rollout happened and one container failed to start, but the
    symptom trails it by five minutes."""
    score = _score("failed_deployment", _deploy_summary(300, 1))
    assert 0.30 < score < 0.85


def test_a_symptom_predating_the_rollout_earns_no_causal_credit():
    """Causality, not proximity: the failure was already under way
    when the deploy landed, so the deploy cannot explain it."""
    before = _score("failed_deployment", _deploy_summary(-30, 0))
    after = _score("failed_deployment", _deploy_summary(30, 0))
    assert before < after
    assert before < engine.ABSTAIN_THRESHOLD


def test_an_oom_incident_does_not_accumulate_failed_deployment_evidence():
    """Regression guard for the taxonomy as a whole: OOM kills produce
    restarts and back-offs, and if those counted as start failures
    every memory trial would grow a competing deployment hypothesis."""
    summary = _summary(
        oom_killed_count=(5, ["k8s_resource_event:1"]),
        memory_peak_ratio=(0.98, ["prometheus:memory_ratio"]),
        restart_delta=(4, ["k8s_resource_event:2"]),
        container_start_failures=(0, []),
        deploy_symptom_lag_seconds=(None, []),
        recent_deploy_diff=(False, []),
    )
    result = engine.correlate(summary)
    assert result["top_category"] == "memory_exhaustion"
    scores = {h["category"]: h["hypothesis_score"] for h in result["hypotheses"]}
    assert scores["failed_deployment"] == 0.0


def test_every_category_stays_below_threshold_on_a_quiet_cluster():
    """The negative-control shape, now that five categories can fire.
    Nothing was injected, so nothing may cross the threshold -- a
    confident call here is the most serious failure the harness
    records, and adding categories is exactly when it could start."""
    quiet = _summary(
        oom_killed_count=(0, []),
        memory_peak_ratio=(0.62, ["prometheus:memory_ratio"]),
        restart_delta=(0, []),
        cpu_throttled_pct=(0.34, ["prometheus:cpu_throttled_pct"]),
        cpu_usage_ratio=(0.21, ["prometheus:cpu_usage_ratio"]),
        p99_latency_delta=(0.04, ["tempo:t1"]),
        error_rate_delta=(None, []),
        downstream_latency_share=(0.42, ["tempo:t1"]),
        downstream_error_origin=(None, []),
        dependency_error_correlation=(False, []),
        recent_deploy_diff=(False, []),
        container_start_failures=(0, []),
        deploy_symptom_lag_seconds=(None, []),
    )
    result = engine.correlate(quiet)
    assert result["decision"] == "no_diagnosis"
    assert result["top_category"] is None
    assert result["top_score"] < engine.ABSTAIN_THRESHOLD


def test_an_unreachable_dependency_is_not_mistaken_for_slowness():
    """A partitioned dependency makes the caller wait, so the latency
    signals all look right -- share 0.999, p99 up. The only thing that
    separates it from real network latency is that the calls are
    *failing*, and traces are where that shows up. Reading only
    log-derived errors, network_latency scored 0.54 and out-ranked the
    correct dependency_outage at 0.45 on a live trial."""
    partitioned = _summary(
        p99_latency_delta=(0.61, ["tempo:t1"]),
        error_rate_delta=(None, []),  # nothing matched the log error pattern
        downstream_latency_share=(0.999, ["tempo:t1"]),
        downstream_error_origin=(1.0, ["tempo:t1"]),
        dependency_error_correlation=(False, []),
    )
    result = engine.correlate(partitioned)
    assert result["top_category"] == "dependency_outage"
    scores = {h["category"]: h["hypothesis_score"] for h in result["hypotheses"]}
    assert scores["network_latency"] < scores["dependency_outage"]


def test_erroring_traces_disqualify_the_without_errors_signal():
    """Presence, not magnitude: any erroring trace in the window means
    this is not 'latency without errors', whatever the log pipeline
    managed to capture."""
    quiet = _summary(
        p99_latency_delta=(2.0, ["tempo:t1"]),
        error_rate_delta=(None, []),
        downstream_error_origin=(None, []),
    )
    erroring = {**quiet, "downstream_error_origin": {"value": 0.0, "evidence_refs": ["tempo:t1"]}}

    assert _score("cpu_throttling", quiet) > 0
    assert _score("cpu_throttling", erroring) == 0.0
