---
failure_category: memory_exhaustion
knowledge_version: "2026.09.1"
source_type: runbook
---

# Memory exhaustion

## Symptoms

Containers terminated with `OOMKilled` and a 137 exit code. Restart
count climbs. Memory working set tracks toward the container's limit
and stays there rather than sawtoothing. Latency may degrade shortly
before each kill, then reset when the container restarts.

## What distinguishes it

A container hitting its own memory limit is killed by the cgroup OOM
killer, not by the scheduler and not by a liveness probe. Two
look-alikes worth ruling out:

- **CPU throttling** also degrades latency but produces no OOMKilled
  terminations and no restart climb.
- **A bad deployment** can cause OOM kills if the new image raised
  memory use or the limit was lowered. Check whether the image or the
  resource limits changed inside the incident window before treating
  this as organic growth.

Working set approaching the limit is not on its own a diagnosis. A
service can sit at 80% of a tight limit indefinitely and be healthy;
what makes it memory exhaustion is the kill.

## Diagnostic steps

1. Confirm the termination reason is `OOMKilled` rather than `Error` or
   `Completed`.
2. Compare working set against the configured limit over the window.
   A steady climb to the limit points at a leak or an undersized
   limit; a sharp spike points at a workload event.
3. Check whether the limit or the image changed recently.
4. Check whether upstream traffic rose in the same window.

## Known remediations

- Restart the pod to clear the immediate condition. This resolves the
  symptom but does not address why memory grew; expect recurrence.
- Roll back the deployment when the increase followed an image change.
- Raise the memory limit when the workload legitimately needs more
  headroom. A limit that leaves no room for normal operation produces
  repeated kills that look like a leak.
- Scale replicas up to spread load if the growth is load-driven.

## Caveats

A restart appearing to fix the problem does not confirm the diagnosis.
Restarting clears many unrelated conditions, which is why remediation
success and diagnosis correctness are recorded separately.
