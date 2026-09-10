"""The enrichment worker must not be killable.

Incremental enrichment is what lets a thin initial diagnosis be revised
as telemetry arrives, so a dead worker does not announce itself: the
incident still opens, still gets its initial context build, still looks
well-formed, and simply never improves. That cost real debugging time
once already -- a transient DNS failure during a cluster restart killed
the thread, and every incident afterwards stayed frozen at tick one
until someone read the enrichment_ticks column and wondered why.
"""
import pytest

from incidentgpt.context import enrichment


class _FakeConnection:
    def __init__(self):
        self.closed = False
        self.commits = 0

    def commit(self):
        self.commits += 1

    def close(self):
        self.closed = True


class _Stop(Exception):
    """Breaks out of the intentionally infinite loop."""


def _run(monkeypatch, connection_factory, process, cycles):
    """Runs the worker for `cycles` polls, then stops it via sleep."""
    remaining = {"n": cycles}

    def _sleep(_seconds):
        remaining["n"] -= 1
        if remaining["n"] <= 0:
            raise _Stop

    monkeypatch.setattr(enrichment.time, "sleep", _sleep)
    monkeypatch.setattr(enrichment, "process_due_enrichments", process)

    with pytest.raises(_Stop):
        enrichment.worker_loop(clients=object(), connection_factory=connection_factory)


def test_a_connection_failure_at_startup_does_not_kill_the_worker(monkeypatch):
    """The exact regression: Postgres's DNS name was briefly
    unresolvable while Core was starting."""
    attempts = {"n": 0}

    def factory():
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise OSError("[Errno -3] Temporary failure in name resolution")
        return _FakeConnection()

    processed = []
    _run(monkeypatch, factory, lambda clients, conn: processed.append(conn), cycles=3)

    # It reconnected and got back to work rather than dying on cycle one.
    assert attempts["n"] == 2
    assert len(processed) >= 1


def test_a_connection_failure_mid_run_is_retried_on_the_next_poll(monkeypatch):
    connections = [_FakeConnection(), _FakeConnection()]
    made = []

    def factory():
        connection = connections[len(made)]
        made.append(connection)
        return connection

    calls = {"n": 0}

    def process(clients, conn):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("connection reset")

    _run(monkeypatch, factory, process, cycles=3)

    assert len(made) == 2, "the broken connection should be replaced, not reused"
    assert connections[0].closed is True


def test_repeated_connection_failures_keep_retrying_rather_than_giving_up(monkeypatch):
    attempts = {"n": 0}

    def factory():
        attempts["n"] += 1
        raise OSError("still down")

    _run(monkeypatch, factory, lambda clients, conn: None, cycles=4)

    # One attempt per poll, and it never stopped trying.
    assert attempts["n"] >= 3


def test_each_poll_ends_its_transaction(monkeypatch):
    """A connection left idle-in-transaction between polls pins a
    snapshot and holds back vacuum."""
    connection = _FakeConnection()
    _run(monkeypatch, lambda: connection, lambda clients, conn: None, cycles=3)
    assert connection.commits >= 2
