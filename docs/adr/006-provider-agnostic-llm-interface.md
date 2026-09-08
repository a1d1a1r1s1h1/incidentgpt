# ADR-006: Provider-agnostic LLM interface

## Status
Accepted

## Context
The Reasoning Engine calls an LLM for hypothesis confirmation/
selection/proposal and (narrowly) for remediation-parameter selection.
Coupling directly to one vendor's SDK would make future provider
comparison (Phase 2) and resilience to API changes harder.

## Decision
Define a small internal `LLMProvider` interface (structured
input/output contract: ranked hypotheses, evidence, RAG context in;
the four-outcome decision schema out). Implement one adapter for v1
(Claude via the Messages API). Additional adapters (OpenAI, local
models via Ollama) are Phase 2 work behind the same interface.

## Consequences
- Swapping or comparing providers later requires a new adapter, not a
  rewrite of the Reasoning Engine.
- v1 ships with only one adapter implemented — the interface exists,
  but multi-provider comparison itself is explicitly Phase 2 scope,
  not a v1 deliverable.
