import inspect

from incidentgpt.context import repository


def test_due_enrichment_query_uses_clock_timestamp_not_now():
    """now() is transaction_timestamp() -- frozen for the life of a
    transaction. The enrichment worker polls on a long-lived
    connection, so now() froze its idea of the current time at the
    first poll and no tick ever came due. clock_timestamp() is
    evaluated per statement.
    """
    source = inspect.getsource(repository.claim_due_enrichments)
    assert "clock_timestamp()" in source
    assert "next_enrichment_at <= now()" not in source


def test_k8s_event_query_carries_the_pre_window_workload_state():
    """A Kubernetes watch only emits on change, so a Deployment nobody
    touched for ten minutes has no rows inside the window -- and the
    first row that appears is already the post-rollout state. Comparing
    only rows within the window then finds nothing changed, and a
    deliberately broken rollout reported recent_deploy_diff=False while
    its own pods sat in ImagePullBackOff.
    """
    source = inspect.getsource(repository.fetch_k8s_resource_events)
    assert "prior_workload_state" in source
    # The baseline is the newest row strictly before the window, one
    # per workload -- not every historical row, which would make the
    # oldest state the baseline.
    assert 'DISTINCT ON (resource_kind, resource_name)' in source
    assert '"timestamp" < %(start)s' in source
    assert 'ORDER BY resource_kind, resource_name, "timestamp" DESC' in source


def test_pre_window_lookback_is_limited_to_workload_kinds():
    """Pod and Event rows must not leak in from before the window --
    they are point-in-time observations, not durable state, and a stale
    OOM row resurfacing is precisely the contamination the lookback
    bound exists to prevent."""
    source = inspect.getsource(repository.fetch_k8s_resource_events)
    prior = source.split("prior_workload_state AS (")[1].split("SELECT * FROM in_window")[0]
    assert "resource_kind IN ('Deployment', 'ReplicaSet')" in prior
    assert "'Pod'" not in prior
    assert "'Event'" not in prior
