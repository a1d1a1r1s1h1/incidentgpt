"""Incident fingerprint computation: namespace + workload + failure
family + time bucket. Two triggers landing in the same bucket for the
same namespace/workload/failure-family collide on the same fingerprint
string, which is what lets a simple `WHERE fingerprint = ... AND
status = 'open'` lookup do the dedup -- no separate time-window query
needed, the bucketing is baked into the string itself.

That same-minute match is only the first of two rules (see service.handle_trigger): a trigger for the same
namespace/workload/failure-family as an incident whose fix has been executed and awaits verification also joins
that incident, whatever the minute, because a remediation disturbs its own pod. A merely `open` incident from an
earlier minute does not absorb a later trigger.

`workload` here is currently the pod's own name, not a resolved
Deployment-level identity -- that's a deliberate simplification for
this phase (good enough for deduping two triggers about the *same*
pod arriving from different sources) rather than pulling in Phase
4.3's topology resolution just for fingerprinting.
"""
from __future__ import annotations

import datetime

DEFAULT_BUCKET_SECONDS = 60


def compute_fingerprint(
    namespace: str,
    workload: str,
    failure_family: str,
    detected_at: datetime.datetime,
    bucket_seconds: int = DEFAULT_BUCKET_SECONDS,
) -> str:
    time_bucket = int(detected_at.timestamp() // bucket_seconds)
    return f"{namespace}:{workload}:{failure_family}:{time_bucket}"
