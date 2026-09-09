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
