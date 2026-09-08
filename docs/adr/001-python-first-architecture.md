# ADR-001: Python-first architecture

## Status
Accepted

## Context
IncidentGPT's core value is AI/ML-heavy: LLM orchestration, RAG
retrieval, and (later) a learned correlation classifier, alongside
Kubernetes API interaction and telemetry-store queries. The team is a
single developer building this in one semester.

## Decision
Build all custom services (IncidentGPT Core, Watcher, Evaluation
Harness) in Python, using FastAPI for the Core service's HTTP surface.

## Consequences
- Best ecosystem fit for the AI/RAG/ML work (LLM SDKs, scikit-learn/
  xgboost, sentence embeddings) and for Kubernetes interaction (the
  official `kubernetes` Python client covers everything needed).
- Weaker fit than Go for building K8s-native controllers/operators,
  but IncidentGPT does not need operator-pattern reconciliation loops
  — a watch-and-react process is sufficient.
- One language across the whole codebase reduces context-switching
  for a solo build and keeps the toolchain (linting, testing, packaging)
  uniform.
- Go may be reconsidered post-thesis for performance-sensitive agents
  if the project evolves into production use (see Scope: Phase 2).
