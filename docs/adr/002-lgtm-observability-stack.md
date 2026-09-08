# ADR-002: Grafana LGTM-lite observability stack

## Status
Accepted

## Context
IncidentGPT needs metrics, logs, and traces storage that Kubernetes
itself does not retain long enough (API server events expire in
~1hr) or at all (there's no built-in trace store). Options considered:
Prometheus/Loki/Tempo (Grafana ecosystem), Elastic stack (ELK),
or a managed SaaS observability backend.

## Decision
Use Prometheus (metrics), Loki (logs), and Tempo (traces) — the
Grafana "LGTM-lite" stack — plus Grafana Alloy as the log-shipping
agent (not Promtail, which reached end-of-life in March 2026).

## Consequences
- One coherent open-source vendor with native OpenTelemetry support
  across all three signal types, minimizing integration glue code for
  a solo build.
- Lighter operationally than a full ELK stack for this scale.
- All three stores have finite retention — this is why the Context
  Builder freezes an Immutable Evidence Snapshot per incident rather
  than relying on being able to re-query these stores later for
  replay/evaluation.
