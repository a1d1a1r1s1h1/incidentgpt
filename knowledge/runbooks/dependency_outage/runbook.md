---
failure_category: dependency_outage
knowledge_version: "2026.09.1"
source_type: runbook
---

# Dependency outage

## Symptoms

A service reports errors or elevated latency while its own resource
usage is normal. Errors originate from calls to a downstream service,
and that downstream service shows its own trouble -- restarts, OOM
kills, throttling, or failed readiness -- in the same window.

## What distinguishes it

The failing service is a victim rather than a cause. Two things
establish that: its own resource signals are unremarkable, and a
service it depends on is independently unhealthy at the same time.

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
2. Check whether any downstream service has fault evidence in the same
   window.
3. Confirm the symptomatic service's own CPU, memory, and restart
   signals are normal.
4. Follow the chain -- the immediate dependency may itself be a victim
   of something further down.

## Known remediations

Remediate the dependency, not the symptomatic service. Restarting the
caller does not fix a broken callee and destroys the evidence of who
was actually failing.

## Caveats

If several services degrade at once with no single shared dependency,
consider a shared substrate -- a node, the network, or a cluster-wide
control plane issue -- rather than a chain of dependency failures.
