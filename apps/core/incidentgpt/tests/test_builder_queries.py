from incidentgpt.context import builder


def test_escape_re2_leaves_hyphens_alone():
    """re.escape() would produce 'payment\\-abc', which RE2 (Prometheus
    and Loki) rejects as an invalid escape -- that 400'd every metrics
    and logs query until it was fixed."""
    assert builder.escape_re2("payment-568dc9d476-6586z") == "payment-568dc9d476-6586z"


def test_escape_re2_escapes_real_metacharacters():
    assert builder.escape_re2("pod.name") == r"pod\.name"
    assert builder.escape_re2("a+b") == r"a\+b"


def test_prometheus_queries_reference_scoped_pods():
    queries = builder.prometheus_queries("demo", {"payment-abc", "checkout-xyz"})
    assert set(queries) == {"memory_ratio", "cpu_throttled_pct", "cpu_usage_ratio"}
    for query in queries.values():
        assert 'namespace="demo"' in query
        assert "checkout-xyz|payment-abc" in query
    # Limits come from kube-state-metrics, not cAdvisor, which does not
    # expose container_spec_memory_limit_bytes on this cluster.
    assert "kube_pod_container_resource_limits" in queries["memory_ratio"]
    assert "container_spec_memory_limit_bytes" not in queries["memory_ratio"]


def test_cpu_usage_ratio_collapses_the_cpu_label_before_joining():
    """container_cpu_usage_seconds_total carries an extra `cpu` label,
    so joining it directly against kube_pod_container_resource_limits
    is many-to-many and Prometheus answers 422."""
    query = builder.prometheus_queries("demo", {"payment-abc"})["cpu_usage_ratio"]
    assert query.startswith("sum by (namespace, pod, container) (rate(")


def test_loki_query_scopes_to_namespace_and_pods():
    logql = builder.loki_query("demo", {"payment-abc"})
    assert logql == '{namespace="demo", pod=~"payment-abc"}'
