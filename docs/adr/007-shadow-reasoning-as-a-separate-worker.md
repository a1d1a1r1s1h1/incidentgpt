# ADR-007: Reasoning runs in shadow, as a separate worker that records events

## Status
Accepted (2026-10-21). The owner chose this shape: built behind an off switch, local Ollama first, and
not turned on before the M2 gate on 28 Oct 2026.

## Context
- The M2 gate (charter, Table 15) is a pipeline that detects, scopes, builds evidence, correlates and
  scores "with no AI component involved" (ADR-004: deterministic correlation first). The live pipeline is
  recorded as `rules_only`.
- The reasoning engine and retrieval are built and tested (ADR-006), but nothing in the live pipeline calls
  them; only the offline replay harness does. The investigation graph therefore greys out **RAG Retrieval**
  and **LLM Reasoning**.
- The only measurement of an LLM so far is that offline replay on 47 frozen snapshots, with a small local
  model (`qwen2.5:7b-instruct`, prompt 1.0): rules only **83.0%**, rules plus LLM **72.3%**, LLM only
  **17.0%** (`apps/evaluation/reports_out/pipeline-comparison.md`). So the LLM does not yet earn a place in
  the diagnosis, and putting it in the live path before the gate would make the M2 evidence stop
  describing the running system.
- The owner still wants those two stages to show real output, so the evaluation can compare the LLM with
  the rules on new trials.
- `triage.pipeline_stage` reads whether an incident's `diagnosis` column is set. A reasoning result written
  there would change an incident's stage, and could be mistaken for the diagnosis.

## Decision
Run retrieval and reasoning in a **separate, optional worker process**
(`python -m incidentgpt.reasoning.shadow`), **off by default**, which records what the model said as an
**event** on the incident. It changes nothing the pipeline decided.

- **Off by default, twice.** The worker is not part of the Core service, so off means it is not running.
  It also refuses to write anything unless `INCIDENTGPT_REASONING=shadow` is set.
- **Read-only toward the pipeline.** It never writes `diagnosis`, `correlation_result`, `status`, the
  remediation plan or the outcome. Core stays `rules_only`; the live pipeline, the M2 evidence and the
  trial harness are untouched.
- **What it does.** For an incident whose enrichment has converged (all four ticks, correlation present),
  not yet reasoned about, detected within a lookback window, it runs the `full` configuration (evidence
  summary + ranked hypotheses + retrieved runbook chunks, to the LLM) once and appends one
  `reasoning_shadow` event: the engine's result, its provenance (provider, model, prompt version,
  retrieved chunk ids and knowledge versions), what it was based on, and how long it took. A failure
  appends `reasoning_shadow_failed`; after two failures it stops trying that incident.
- **How it shows.** `/api/v1/incidents/{id}` gains a read-only `shadow` section (the latest event), and
  `diagnosis` stays null. The investigation graph lights the RAG and LLM nodes from it, labelled "shadow",
  and the Diagnosis node stays the rules' diagnosis. The animated wire from the LLM to the diagnosis stays
  off, because the LLM did not feed it.
- **Provider.** Local Ollama by default (no key, no spend, `http://localhost:11434`); the Claude provider
  is selectable (`INCIDENTGPT_LLM_PROVIDER=claude`, key from `ANTHROPIC_API_KEY`, and spend the owner has
  approved).

## Alternatives considered
- **Wire it into Core's enrichment thread.** Closest to "live", but it changes the pipeline's recorded
  configuration before the gate, puts model latency (tens of seconds to minutes on a laptop CPU) in the
  same process as detection, and needs the pods to reach Ollama on the host and a model key in the
  cluster. Rejected for now; the module is written so a later Deployment can run the same worker.
- **Write the result into `diagnosis`.** It would change `pipeline_stage` and read as the diagnosis.
  Rejected.
- **A new column or table.** `incident_events` is already the pipeline's append-only audit trail, keeps
  every run with a timestamp, and needs no migration. Rejected as unnecessary.
- **Do not build it before Sprint 4.** Leaves two stages permanently grey and delays the data the
  held-out comparison needs.

## Consequences
- Easier: the M2 evidence is unaffected; shadow results accumulate with full provenance, so the LLM can be
  compared with the rules on new trials; the LLM cannot influence a diagnosis, a plan or an approval.
- Harder: one more process to run; shadow output lives in events, not on the incident row; event payloads
  are a few KB each.
- Risks: a slow or hung model (bounded by the provider's timeout and by two attempts per incident); a
  model that is wrong (it is only ever shown labelled as shadow, and its citations are checked against the
  incident's real evidence by the existing guardrails).
- How we will know it was the wrong call: if, on new trials, the shadow result never beats rules-only, the
  answer is to leave it off. Turning it on stays the owner's decision, and the pipeline's recorded
  configuration changes only by a separate, dated decision (evaluation-validity.md, section 7 is the model
  for recording such a change).
