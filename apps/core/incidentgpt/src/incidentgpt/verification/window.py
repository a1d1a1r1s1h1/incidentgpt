"""How soon after a fix the check can honestly be made.

Verification compares the evidence window since `executed_at` with the evidence the diagnosis was scored on.
A check made seconds after a restart has nothing to compare, so it records "not recovered": a verdict that is
immutable and cannot be redone. Until this window has passed, the console shows a wait instead of a live
button and the route refuses without recording anything.

The window is a floor, not a promise of recovery: the check itself still decides.
"""
from __future__ import annotations

import datetime
import math
import os
from collections.abc import Mapping

ENV_VAR = "INCIDENTGPT_MIN_VERIFICATION_WINDOW_SECONDS"

# Long enough for a restarted pod to start, be scraped and show a post-fix window; short enough for a demo.
DEFAULT_MIN_WINDOW_SECONDS = 180


def min_window_seconds(env: Mapping[str, str] | None = None) -> int:
    """The configured minimum, in whole seconds.

    A missing, empty, non-numeric or negative setting falls back to the default: a typo must never switch the
    guard off. Setting 0 on purpose does (for a rehearsal).
    """
    raw = (os.environ if env is None else env).get(ENV_VAR)
    if raw is None:
        return DEFAULT_MIN_WINDOW_SECONDS
    try:
        value = int(raw.strip())
    except ValueError:
        return DEFAULT_MIN_WINDOW_SECONDS
    return value if value >= 0 else DEFAULT_MIN_WINDOW_SECONDS


def executed_at_of(execution: Mapping[str, object]) -> datetime.datetime | None:
    """When the fix was applied, as a UTC-aware time, or None if the record has no usable one.

    Display code treats None as "no wait to show": a bad timestamp must never block a page.
    """
    raw = execution.get("executed_at")
    if not isinstance(raw, str):
        return None
    try:
        moment = datetime.datetime.fromisoformat(raw)
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=datetime.timezone.utc)


def opens_at(executed_at: datetime.datetime, window_seconds: int) -> datetime.datetime:
    return executed_at + datetime.timedelta(seconds=window_seconds)


def seconds_remaining(executed_at: datetime.datetime, now: datetime.datetime, window_seconds: int) -> int:
    """Whole seconds until verification opens, rounded up; 0 once it is open."""
    return max(0, math.ceil((opens_at(executed_at, window_seconds) - now).total_seconds()))


def clock(moment: datetime.datetime) -> str:
    """`23:09:07Z`: the same short UTC form the stage lines use."""
    return moment.astimezone(datetime.timezone.utc).strftime("%H:%M:%SZ")
