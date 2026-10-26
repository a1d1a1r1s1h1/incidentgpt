# Talking points: the RAG and LLM section of the investigation graph

For the M2 demonstration (Thursday 29 October 2026). It explains the two cards that sit beside the rules in
the investigation graph, where the code is, and what the numbers do and do not show. Written 2026-10-26.
It describes the system **as it is**: the AI layer runs beside the rules and does not make the diagnosis.

## What to say (30 seconds)

"The diagnosis is made by deterministic rules, with no AI in it. Beside it, a separate worker runs an AI
layer on the same incident. **RAG Retrieval** finds the relevant runbook passages. **LLM Reasoning** reads the
evidence, the rules' ranked hypotheses and those passages, and either confirms, revises or abstains. Its
answer is recorded and shown, but it never changes the diagnosis, the status or the plan, and the card says so."

## What runs when

1. The pipeline detects the incident, scopes it, gathers evidence and ranks hypotheses with the rules.
2. The **shadow worker** ([shadow.py](../../apps/core/incidentgpt/src/incidentgpt/reasoning/shadow.py)) is a
   separate process. It picks up incidents whose evidence has finished converging and that have no result yet.
3. It retrieves runbook chunks, then lets the model look up evidence with tools. The decision has four
   outcomes: confirm a candidate, select an alternate, propose a new cause, or abstain.
4. A **grounding check** (outside the model) tests that its citations point at real evidence and that the
   required fields are present.
5. It appends one `reasoning_shadow` event. The graph shows the newest event for that incident.

## How to read the two cards

- **RAG Retrieval:** "6 runbook chunks, knowledge 2026.09.1" means six passages from a 25-chunk runbook corpus,
  with the corpus version stamped on it.
- **LLM Reasoning:** "selected memory_exhaustion (0.85), citations grounded, lovable-gateway:google/gemini-3.8-flash"
  gives the choice, its self-reported confidence (not a calibrated probability), whether the grounding check
  passed, and which model said it. "Abstained" means it declined to conclude.
- **Both are dashed and say "shadow - not the diagnosis".** The wire from the LLM into Diagnosis never lights,
  and the Diagnosis card says "rules only - no LLM involved".
- An incident the worker has not reasoned about shows "not wired" on both. That wording predates the worker and is
  misleading for such an incident; it should read "not run for this incident".
- The Core console says "citations NOT grounded" where the hosted app says "grounding check failed". Same
  meaning: the check failed, which can be a missing field and not only a false citation.

## Where to point in the code

| What | Where |
|---|---|
| The card states, from the event | [pipeline.py](../../apps/core/incidentgpt/src/incidentgpt/pipeline.py), `_reasoning_nodes` |
| The reasoning loop and its tools | [engine.py](../../apps/core/incidentgpt/src/incidentgpt/reasoning/engine.py), [schemas.py](../../apps/core/incidentgpt/src/incidentgpt/reasoning/schemas.py) |
| The prompt | [prompt.py](../../apps/core/incidentgpt/src/incidentgpt/reasoning/prompt.py) |
| The grounding check | [guardrails.py](../../apps/core/incidentgpt/src/incidentgpt/reasoning/guardrails.py) |
| The model seam (Claude, Ollama, Gemini behind one interface) | [provider.py](../../apps/core/incidentgpt/src/incidentgpt/reasoning/provider.py) |
| Retrieval over the runbooks | [rag/](../../apps/core/incidentgpt/src/incidentgpt/rag), [knowledge/runbooks](../../knowledge/runbooks) |
| Why it is shadow | [ADR-007](../adr/007-shadow-reasoning-as-a-separate-worker.md) |
| Why Gemini through Lovable | [ADR-009](../adr/009-gemini-through-the-lovable-gateway.md) |
| Hosted side (the `incident-helper-ai` repo) | `src/lib/incidentgpt/shadow.ts` (the API mapping), `src/lib/incidentgpt/pipeline-graph.ts` (the graph) |

## What the evidence says

Reproduce it: `python scripts/shadow_vs_ground_truth.py --model google/gemini-3.8-flash` (read-only; needs the
Postgres forward). It scores the shadow result on the labelled trial incidents against the injected truth, the
same way the replay rows are scored, and puts the live rules beside it on the same incidents.

On 46 trial incidents (2026-10-26, Gemini 3.8 Flash through the Lovable gateway):

| | trials | PASS | FAIL | ABSTAINED | pass rate [95% Wilson] |
|---|---|---|---|---|---|
| shadow reasoning | 46 | 40 | 1 | 5 | 87.0% [0.74-0.94] |
| rules (live) | 46 | 39 | 4 | 3 | 84.8% [0.72-0.92] |

- **Those two intervals overlap almost completely: they are comparable, not "better".** What differs is the
  kind of error. The model made one wrong confident call (a false positive on a negative control, TRIAL-0044)
  against the rules' four wrong calls.
- **By fault class:** all 18 memory-exhaustion, 5 dependency-outage and 6 failed-deployment trials passed.
  Network latency was 5 of 8, with the same three abstentions as the rules.
- **The unknown fault (DNS, 2 trials):** the rules confidently named the wrong cause both times (a dependency
  outage); the model abstained both times. That is the clearest case for the AI layer, on two trials.
- **Across all 201 incidents it reasoned about:** 200 passed the grounding check; of the 129 times it named a
  cause, 126 matched the rules; it abstained 72 times, 64 of them where the rules also abstained.
- **The smaller local model did worse:** on 50 replayed trials (Ollama, `qwen2.5:7b-instruct`) rules only
  42/50, rules plus LLM 36/50, LLM alone 8/50. The model matters a great deal.

## Questions to expect, and straight answers

- **"Is the AI making the diagnosis?"** No, by design. The diagnosis, status and plan are the rules'. The M2 gate
  is defined as a pipeline with no AI in it, and the evidence is recorded as `rules_only`.
- **"Is its agreement with the rules independent confirmation?"** No. It is handed the rules' ranked hypotheses,
  so agreement is partly by construction. The informative cases are where it deviates or abstains.
- **"Is 87% your accuracy?"** No. These are the development trials the rules were tuned on, not a held-out set,
  and several classes have only a handful of trials (two for DNS, seven negative controls). The held-out
  evaluation comes after the abstention threshold is frozen.
- **"Is the retrieval a real vector search?"** Not yet. It is an in-memory index with a deterministic hashing
  embedder over 25 chunks. The pgvector store in ADR-003 is not built.
- **"Where does the data go?"** For the Gemini runs, evidence goes to Lovable and Google. Lovable keeps full
  request and response content for 90 days by default on Free and Pro workspaces. It is demo-cluster
  telemetry only, with no personal data.
- **"Why did it abstain so often (72)?"** Abstaining is one of its four allowed decisions, and 64 of the 72 are
  on incidents where the rules also abstained (mostly fault-free latency blips). Eight are incidents where the
  rules named a cause and it did not; whether that is too cautious is an open evaluation question.
- **"Can it break the pipeline?"** It runs in a separate process and only appends events; the pipeline never
  depends on it. A failed model call is recorded as a failure event and the worker carries on. A refusal by the
  provider (no credits, a wrong token, a rate limit) stops the worker and records nothing.

## The direction

The project owner wants the AI to make the diagnosis. That is the design spec's intended end state (the
Reasoning Engine's four-outcome decision becomes the diagnosis, with grounding checked outside the model, and
diagnosis and remediation kept as separate stages), and it comes **after the M2 gate**, which is the no-AI
baseline. It is not built and it is not designed yet. Do not describe it as built.
