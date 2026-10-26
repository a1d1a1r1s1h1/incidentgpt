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

Phases 0-13 of 14 are built. Phase 14 (a learned correlation baseline)
is the stretch item and has not been started.

The live pipeline runs end to end against a local `kind` cluster and is
deterministic throughout: watch -> detect -> build context -> correlate
-> plan remediation -> policy check -> human approval -> execute ->
verify. It has been evaluated by live Chaos Mesh fault injection across
all five failure classes plus negative controls and one held-out
unknown fault. Remediation is real -- approving executes against the
cluster -- and a fail-closed policy limits it to the `demo` namespace.

The LLM Reasoning Engine (Claude and local Ollama providers) and RAG
retrieval are built and unit-tested, and are exercised by the offline
replay and ablation harness (Phase 13), but they are not wired into the
live pipeline, so live diagnoses are rules-only. Of the six ablation
configurations, `rules_only`, `llm_only` and `rules_llm` have complete
runs; `llm_rag` and `full` have not been run yet, and `ml_llm` needs
Phase 14.

The operator console is server-rendered by the core service
(`apps/core/incidentgpt/src/incidentgpt/api/`) behind a login.
`frontend/` stays empty on purpose: the React frontend lives in a
separate repository (`incident-helper-ai`, built with Lovable) and is
being integrated through a JSON API under `/api/v1`.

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
- `knowledge/incidents/` — a generated, read-only export of the incident cases (what happened, the fix, how it
  turned out), written from the database by `scripts/export_cases.py`; the cases themselves live in Postgres
  (ADR-011) and are not edited here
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
