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

Phase 11 of 14. The deterministic pipeline runs end to end against a
local `kind` cluster: watch -> detect -> build context -> correlate,
evaluated by live Chaos Mesh fault injection across all five failure
classes plus negative controls and one held-out unknown fault.

The LLM Reasoning Engine and RAG retrieval are built and unit-tested
but not yet wired into the live pipeline, so current results are the
rules-only configuration. Remediation (Phase 12) and its human-approval
UI are not started -- `frontend/` is deliberately empty.

See the Build Order in the design spec for what remains.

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

Requires Python 3.12, Docker, `kind`, `kubectl` and `helm`. See
[docs/running-locally.md](docs/running-locally.md) for the full setup
and how to run trials, and `docs/adr/` for the technology choices and
their rationale.

Threats to the validity of the live evaluation, and the guards built
against each, are recorded in
[docs/experiments/evaluation-validity.md](docs/experiments/evaluation-validity.md).
