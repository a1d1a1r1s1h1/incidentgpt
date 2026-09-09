---
failure_category: network_latency
knowledge_version: "2026.09.1"
source_type: runbook
---

# Network latency

## Symptoms

p99 latency rises sharply while CPU and memory stay normal. Trace
spans show time spent waiting rather than computing: the caller's span
is long, the callee's own span is short, and the gap between them is
where the time went. Timeouts may appear at the caller if the added
delay exceeds its budget.

## What distinguishes it

The decisive signal is *where* the time is spent. Compute-bound
slowness shows a long callee span; network delay shows a short callee
span inside a long caller span. Resource exhaustion is ruled out by
normal CPU and memory.

If latency rose and the callee is also throttling or OOM-killing, the
network is probably not the cause -- the dependency is degraded and the
latency is downstream of that.

## Diagnostic steps

1. Compare caller and callee span durations for the same trace. The
   difference is transit plus queueing.
2. Confirm CPU throttling and memory pressure are absent on both ends.
3. Check whether the latency affects one service pair or everything on
   a node -- node-wide effects point at the host or its network, not
   the application.
4. Check for DNS resolution delay, which presents as latency on the
   first call of a connection rather than uniformly.

## Known remediations

Network-level faults are generally not fixed by restarting the
application. Identify the affected path first -- pod, node, or service
mesh -- and treat the layer that is actually degraded. Restarting a pod
that is merely a victim of network delay moves the problem rather than
fixing it.

## Caveats

Injected network delay and a genuinely overloaded dependency look
similar from the caller's side. Confirm the callee is healthy before
concluding the network is at fault.
