"""The evaluation's memory epoch: recall can be limited to cases that concluded since a date.

The held-out evaluation compares `full` (memory on) with `full_no_memory`. The memory it should be allowed to use
is the training slice's cases, not every case ever written: the earliest cases come from known defects (an
executor bug, a verification that counted the wrong events), and counting them would measure those defects, not
the memory. `since` is the lower bound that expresses "the epoch starts here". The upper bound (`as_of`) is
unchanged, and with no `since` nothing changes.
"""
from __future__ import annotations

import datetime

import pytest
from incidentgpt.memory import recall
from test_memory_recall import EMBEDDER, KEY, concluded, day, incident_dict

pytestmark = pytest.mark.db

SECONDS = 190.0  # what `concluded` adds to the detection time


def _ids(found) -> set[str]:
    return {item.case.case_id for item in found}


def test_the_seen_before_line_can_start_at_a_date(scratch_db):
    for days in (0, 1, 2):
        concluded(scratch_db, days=days)

    everything = recall.seen_before_as_of(scratch_db, **KEY, as_of=day(3))
    since_day_one = recall.seen_before_as_of(scratch_db, **KEY, as_of=day(3), since=day(1))

    assert everything.occurrences == 3
    assert since_day_one.occurrences == 2
    assert since_day_one.attempts == 2


def test_since_includes_a_case_that_concluded_exactly_then(scratch_db):
    concluded(scratch_db, days=0)
    concluded(scratch_db, days=1)
    exactly = day(1) + datetime.timedelta(seconds=SECONDS)

    assert recall.seen_before_as_of(scratch_db, **KEY, as_of=day(3), since=exactly).occurrences == 1
    assert recall.seen_before_as_of(scratch_db, **KEY, as_of=day(3), since=exactly + datetime.timedelta(seconds=1)) is None


def test_the_recent_cases_in_the_line_respect_since_too(scratch_db):
    (old, _), (new, _) = concluded(scratch_db, days=0), concluded(scratch_db, days=2)

    seen = recall.seen_before_as_of(scratch_db, **KEY, as_of=day(5), since=day(1))

    assert [ref.case_id.split(":")[0] for ref in seen.recent_cases] == [str(new)]
    assert str(old) not in [ref.case_id.split(":")[0] for ref in seen.recent_cases]


def test_similar_cases_can_start_at_a_date(scratch_db):
    concluded(scratch_db, days=0)
    concluded(scratch_db, days=2)
    query = EMBEDDER.embed("memory exhaustion payment")

    def found(**kwargs):
        return recall.similar_cases(
            scratch_db, namespace="demo", workload="payment", categories=["memory_exhaustion"],
            as_of=day(5), query_vector=query, **kwargs,
        )

    assert len(found()) == 2
    assert len(found(since=day(1))) == 1


def test_no_since_changes_nothing(scratch_db):
    concluded(scratch_db, days=0)
    concluded(scratch_db, days=1)

    assert recall.seen_before_as_of(scratch_db, **KEY, as_of=day(3), since=None).occurrences == 2


def test_the_workers_recall_threads_since_through(scratch_db, real_recall_case_context):
    concluded(scratch_db, days=0)
    concluded(scratch_db, days=2)
    incident = incident_dict(
        detected_at=day(5),
        correlation_result={"hypotheses": [{"category": "memory_exhaustion", "hypothesis_score": 0.9, "signals": []}]},
        evidence_summary={},
    )

    everything = real_recall_case_context(scratch_db, incident)
    epoch = real_recall_case_context(scratch_db, incident, since=day(1))

    assert everything.available == 2
    assert epoch.available == 1
    assert len(epoch.case_ids) == 1
