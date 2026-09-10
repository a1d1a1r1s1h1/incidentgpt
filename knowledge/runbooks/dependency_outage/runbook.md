---
failure_category: dependency_outage
knowledge_version: "2026.09.2"
source_type: runbook
---

# Dependency outage

## Symptoms

A service reports errors or elevated latency while its own resource
usage is normal. Errors originate from calls to a downstream service.

That dependency may look sick in the same window -- restarts, OOM
kills, throttling, failed readiness -- or it may look perfectly
healthy. The second case is the one that misleads. When a dependency
is unreachable rather than unwell, it never receives the request, so
it emits no error, no log line, and no span at all: the only evidence
is the caller's own outbound call failing. An absence of trouble on
the dependency is therefore not evidence that the dependency is fine.

## What distinguishes it

The failing service is a victim rather than a cause. Two things
establish that: its own resource signals are unremarkable, and its
failures occur on calls out rather than in its own work.

Note the second is deliberately about *where the error was raised*,
not about which service reported it. An erroring outbound call is
evidence of a dependency problem whether or not the dependency is
reachable enough to complain.

The application dependency graph matters here, not the infrastructure
topology. Two services can share a node without one depending on the
other; what makes this a dependency outage is an observed call edge
from the symptomatic service to the unhealthy one.

Direction is easy to get backwards. Errors surfacing loudly in the
upstream service do not make it the cause -- it is usually where the
symptom is most visible.

## Diagnostic steps

1. Identify the downstream services from trace call edges, not from
   naming or co-location.
2. Check whether the failures occur on outbound calls -- an erroring
   client span -- rather than in the service's own handling.
3. Check whether any downstream service has fault evidence in the same
   window, remembering that finding none does not clear it.
4. Confirm the symptomatic service's own CPU, memory, and restart
   signals are normal.
5. Follow the chain -- the immediate dependency may itself be a victim
   of something further down.

## Known remediations

Remediate the dependency, not the symptomatic service. Restarting the
caller does not fix a broken callee and destroys the evidence of who
was actually failing.

## Caveats

If several services degrade at once with no single shared dependency,
consider a shared substrate -- a node, the network, or a cluster-wide
control plane issue -- rather than a chain of dependency failures.
