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
    assert [h["category"] for h in result["hypotheses"]] == ["memory_exhaustion", "cpu_throttling"]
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
    assert len(result["hypotheses"]) == 2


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
