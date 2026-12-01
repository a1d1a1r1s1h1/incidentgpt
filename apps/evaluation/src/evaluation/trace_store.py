"""Did the trace store (Tempo) fail while a trial was running?

Core's context builder logs `tempo baseline search failed` / `tempo incident search failed` when Tempo does not
answer, and carries on without the trace-derived features; a failed scope computation is logged the same way. A trial
that ran through such a failure was diagnosed on partial evidence. That is the apparatus failing, not the system
abstaining, and the empty-evidence guard cannot see it when some metric features still have values (pilot P2,
TRIAL-7007: three of thirteen; docs/experiments/evaluation-validity.md, section 10).

This module is the pure half: reading the failures out of a Core log read with timestamps, and wording the exclusion.
Reading the log is `LiveHarness.watch_trace_store`.
"""
from __future__ import annotations

import dataclasses
import datetime
import re
from collections import Counter

MARKERS = (
    "tempo baseline search failed",
    "tempo incident search failed",
    "scope computation failed",
)
MAX_LINES = 50
MAX_LINE_CHARS = 240
# The Kubernetes log API's timestamps=True prefix: RFC 3339, nanoseconds, always UTC.
_TIMESTAMP = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d+))?Z\s")


@dataclasses.dataclass(frozen=True)
class TraceStoreWatch:
    """What was learned about the trace store during a trial: the failure lines Core logged, or why that could not be
    found out (an unreadable log is not a clean one)."""

    failures: tuple[str, ...] = ()
    unreadable: str | None = None


def _timestamp_of(line: str) -> datetime.datetime | None:
    match = _TIMESTAMP.match(line)
    if match is None:
        return None
    microseconds = int(((match.group(2) or "") + "000000")[:6])
    return datetime.datetime.fromisoformat(match.group(1)).replace(microsecond=microseconds, tzinfo=datetime.UTC)


def failures_since(log: str, since: datetime.datetime) -> tuple[str, ...]:
    """The failure lines in `log` from `since` on, capped so a runaway log cannot flood a trial record. A failure line
    with no readable timestamp cannot be ruled out, so it is kept."""
    found: list[str] = []
    for line in log.splitlines():
        if not any(marker in line for marker in MARKERS):
            continue
        stamp = _timestamp_of(line)
        if stamp is not None and stamp < since:
            continue
        found.append(line.strip()[:MAX_LINE_CHARS])
        if len(found) == MAX_LINES:
            break
    return tuple(found)


def exclusion_reason(watch: TraceStoreWatch) -> str | None:
    """The reason a trial is excluded, or None when the trace store was confirmed to have stayed up."""
    if watch.unreadable:
        return (
            "could not confirm the trace store stayed up during the trial (Core's log could not be read: "
            f"{watch.unreadable}), so the evidence cannot be trusted as complete: an apparatus failure, not an "
            "abstention"
        )
    if not watch.failures:
        return None
    stamps = sorted(stamp for stamp in map(_timestamp_of, watch.failures) if stamp is not None)
    window = (
        f"between {stamps[0]:%H:%M:%S} and {stamps[-1]:%H:%M:%S} UTC" if stamps else "at a time that could not be read"
    )
    count = f"{MAX_LINES} or more" if len(watch.failures) >= MAX_LINES else str(len(watch.failures))
    kinds = Counter(next(marker for marker in MARKERS if marker in line) for line in watch.failures)
    detail = ", ".join(f"{marker} x{number}" for marker, number in sorted(kinds.items()))
    return (
        f"the trace store (Tempo) failed during the trial: Core logged {count} failure line(s) {window} ({detail}). "
        "The trace-derived evidence is missing or partial, so the diagnosis was made on incomplete evidence: an "
        "apparatus failure, not an abstention"
    )
