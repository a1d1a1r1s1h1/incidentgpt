# IncidentGPT

AI-assisted Kubernetes incident diagnosis system. Correlates telemetry
(metrics, logs, traces, Kubernetes events, deployment history) into
structured evidence, ranks root-cause hypotheses using deterministic
correlation (and, later, a learned classifier), reasons over the
evidence with an LLM grounded in a retrieval-augmented knowledge base,
and recommends bounded, human-approved remediation actions. Evaluated
against controlled Chaos Mesh fault injection on root-cause accuracy,
diagnostic time, false diagnosis rate, and remediation effectiveness.

See [docs/architecture/technical-design-spec.md](docs/architecture/technical-design-spec.md)
for the full design, v1/Phase-2 scope split, and the phased build order.

## Status

Early build — Phase 0 (repository + environment) in progress. See the
Build Order and Implementation Plan sections of the design spec for
what's next.

## Repository layout

- `apps/core/incidentgpt/` — the modular-monolith FastAPI service
  (detector, context builder, correlation engine, reasoning engine,
  RAG, remediation planner, policy engine, verification)
- `apps/watcher/` — standalone Kubernetes resource watcher
- `apps/evaluation/` — offline/live evaluation harness (Chaos Mesh
  experiments, replay, scoring, reports)
- `knowledge/runbooks/` — hand-authored, versioned runbooks per
  failure category (RAG corpus source)
- `faults/` — Chaos Mesh experiment definitions and scripted faults
- `infra/` — Kubernetes/Helm manifests and observability stack config
- `docs/adr/` — architecture decision records
- `docs/architecture/` — the technical design specification

## Development setup

Requires Python 3.12, Docker, and `kind`. See `docs/adr/` for the
technology choices and rationale.
