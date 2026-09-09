---
failure_category: cpu_throttling
knowledge_version: "2026.09.1"
source_type: runbook
---

# CPU throttling

## Symptoms

Elevated `container_cpu_cfs_throttled_periods_total` relative to total
periods. CPU usage pinned at the configured limit. Request latency
degrades -- often substantially -- while error rates stay flat. No
container terminations.

## What distinguishes it

Latency degradation *without* a matching error spike is the
characteristic shape. When latency and errors rise together, something
is failing rather than being throttled, and the cause is more likely a
dependency outage or a bad deployment.

Some throttling is normal. A container with a tight CPU limit doing
real work will throttle at a low level continuously; that is the
limit doing its job, not an incident. What matters is throttling well
above the workload's own baseline, together with usage sitting at the
limit.

## Diagnostic steps

1. Compute the throttled fraction over the window and compare it to
   the same workload's quiet-period baseline, not to zero.
2. Check whether CPU usage is pinned at the limit. Throttling without
   usage at the limit suggests a noisy neighbour or a limit that was
   just lowered.
3. Confirm error rates did *not* rise with latency.
4. Check whether the CPU limit or replica count changed recently.

## Known remediations

- Raise the CPU limit when the workload's demand is legitimate.
- Scale replicas up to spread the work across more cgroups.
- Roll back if a deployment lowered the limit or raised CPU demand.

## Caveats

Throttling is a symptom of a limit being reached, and the right fix
depends on whether the demand is legitimate. Raising limits to silence
throttling on a workload that is spinning wastes capacity and hides
the real fault.
