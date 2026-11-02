# ADR-010: The AI makes the diagnosis; the rules are its input and its fallback

## Status
**Amended by [ADR-012](012-log-excerpts-for-the-ai.md) (proposed): the AI may read bounded log excerpts, which relaxes
the "never a raw log dump" restriction below.**

Accepted (2026-10-26). The owner directed it, approved this record, and approved two decisions in chat:
(1) when the AI abstains, the diagnosis stays "abstained" (no plan), and only an AI *failure* falls back to
the rules, labelled; (2) it is built for the 29 October demonstration, with a rehearsal on the 28th and a
return to rules-only if that rehearsal fails.

It supersedes ADR-007's "the model never writes the diagnosis" **in `ai` mode only**. ADR-007 stands in `shadow`
mode, which stays the default. The M2 gate record (rules only, `rules_only`) is unchanged: it is the evidence
for the gate, and this is what follows it.

## Context
- The M2 gate is a pipeline with no AI component, recorded as `rules_only`. The shadow worker (ADR-007)
  runs the AI beside it and never writes the diagnosis.
- On the 46 labelled trial incidents Gemini 3.8 Flash scored 40 pass / 1 fail / 5 abstain (87.0%, 95% interval
  0.74-0.94) against the live rules' 39 / 4 / 3 (84.8%, 0.72-0.92): comparable, with one wrong confident call
  against four. On the two unknown-fault (DNS) trials the rules named the wrong cause both times and the model
  abstained both times. These are development trials, not held out (`scripts/shadow_vs_ground_truth.py`).
- The design spec's intended end state is the Reasoning Engine's decision becoming the diagnosis, grounding
  checked outside the model, diagnosis and remediation kept as separate stages.
- The data model already reserves `incidents.diagnosis` for "the LLM's diagnosis"; it is null today, and
  `correlation_result` holds the rules'. But "the diagnosis" shown to people and fed to the planner is derived
  from the rules in about ten places, and the remediation plan is computed and stored from the rules' category at
  enrichment (`context/enrichment.py`).

## Decision
**The rules and the AI work together, and the answer is the AI's.**

1. **The rules do the deterministic part.** They gather evidence and rank hypotheses (unchanged, tested). The AI
   is handed that ranking, the retrieved runbook passages and scoped evidence lookups, as in the `full`
   configuration.
2. **The AI's decision is the diagnosis, and so is its explanation.** In `ai` mode the diagnosis shown is the
   AI's category and its own grounded rationale, not a template filled from the rules. The evidence list stays
   deterministic so every line traces to a source.
3. **Where it is decided.** The existing worker, in a new `ai` mode, writes `incidents.diagnosis` (decision,
   category, rationale, cited evidence, grounding result, provider and model, timestamps). It also appends the
   existing `reasoning_shadow` event for audit. Core gains one setting, `INCIDENTGPT_DIAGNOSIS_MODE=rules|ai`,
   **default `rules`**: with it unset, nothing about today's behaviour changes, so the code can be deployed
   first and switched on later.
4. **One seam.** A single function, `effective_diagnosis(incident)`, returns the status, category, source and
   explanation. The graph, the console, the list, the API, the narrative and the planner all read it. No
   other place may derive a diagnosis from `correlation_result`.
5. **The action plan stays deterministic.** The planner maps the effective category through the closed
   catalogue; the policy gate and the human approval are unchanged. The AI never names an action.

### What the effective diagnosis is, in `ai` mode

| State | Effective diagnosis | Label | Plan |
|---|---|---|---|
| Evidence not yet converged | pending | | none |
| Converged, AI has not answered (up to 120 s) | pending: "the AI is reasoning" | | none yet |
| AI confirmed a candidate or selected an alternate, grounded | the AI's category and rationale | AI diagnosis | from that category |
| AI proposed a cause outside the taxonomy, grounded | the proposed cause as text | AI proposes | none ("not in the remediation catalog") |
| **AI abstained** | **abstained**; the rules' ranking stays visible | AI abstained | none |
| AI answer failed the grounding check | the rules' category | rules (AI answer ungrounded) | from the rules' category |
| AI failed, the worker is down, or no answer 120 s after convergence | the rules' category | rules (AI unavailable) | from the rules' category |

An AI abstention is deliberately **not** a fallback: the DNS case shows why. Falling back to the rules there
would bring the confident wrong answer back.

### The stored plan
Enrichment keeps writing a plan from the rules' category at each tick, as today. In `ai` mode, when the AI
decides, the worker recomputes the plan from the AI's category and writes or clears the stored plan **only if
nothing has been approved, rejected or executed for the incident**. A plan that a person has acted on is never
touched. This stops the stored plan, and the "awaiting approval" stage that reads its presence, disagreeing with
the diagnosis.

### The trial record stays honest
In `ai` mode the harness waits (bounded) for the effective diagnosis, scores *that* with the same function the
replay rows use, and records the real configuration (`full`), the provider and model, `diagnosis_source`
(`ai` or `rules`) and whether it fell back. A trial must never say `rules_only` when the AI decided.

### The hosted app
`diagnosis` stops being forced to null: the schemas, mappers and graph show the AI's diagnosis with its source
and model, the wire from the LLM into Diagnosis lights, and the Diagnosis card says which source made it. The
frontend rules that say "the diagnosis stays null" are rewritten in the same change.

### Kill switch
Set `INCIDENTGPT_DIAGNOSIS_MODE=rules` (one rollout) or stop the worker (the diagnosis falls back to the rules,
labelled, after 120 s). Incidents the AI already diagnosed keep their label. The rules-only evidence is not
affected by either.

## Consequences
- **The demo is no longer a "no AI" run.** The narrative says so; the recorded `rules_only` trials remain the
  gate evidence. The honest claim is that the AI diagnoses and is comparable to the rules on the development
  trials, and abstains where the rules are confidently wrong. Not "better", and not a held-out accuracy.
- **The live run depends on the internet** (Lovable and Google) and on credits. A provider refusal or outage
  falls back to the rules, labelled; it does not stall the pipeline.
- **The worker becomes a required component in `ai` mode.** Without it the system degrades to the rules after
  120 s, visibly.
- **Evidence leaves the laptop** for every incident in this mode (ADR-009).
- **It is a large change two days before a demo.** The build is ordered so each step ships safely on its own
  (below), and there is a cut line.

## Build order and schedule
1. `effective_diagnosis` and the mode setting, with every Core consumer switched to it. In `rules` mode the
   output is **identical to today**, proved by tests. Safe to deploy alone.
2. The worker's `ai` mode: write the diagnosis, recompute the plan, bounded retries, fail-closed.
3. Core display in `ai` mode: graph, console, narrative, list, API, OpenAPI regenerated.
4. The harness: wait for, score and honestly record the effective diagnosis.
5. The frontend: schemas, mappers, graph, tests, rules rewritten; publish.
6. Deploy Core in `rules` mode and confirm nothing changed (one trial); then switch to `ai`.
7. Rehearse in `ai` mode (28 Oct), and in `rules` mode as the fallback.

Every step is test-first. Steps 1 to 4 and a rules-mode deploy by Tuesday evening, or the demo stays as
rehearsed (rules diagnose, the AI beside them).

## Risks
- A change to Core, the harness and the hosted app, close to a demo: mitigated by the default-off setting, the
  identical-output proof in step 1, and the cut line.
- Gemini's tool-calling and the grounding check on live incidents are proven on 201 backfilled incidents (200
  grounded) but not yet inside a live run.
- Credit exhaustion mid-demo: falls back to the rules, labelled.

## Amendments
Found while building it (2026-10-26). The decisions above stand.

### Amendment 1: history is `rules (AI did not run)`, never "the AI is reasoning"
Switching to `ai` mode would otherwise show every incident from before it as pending for ever, or label it
"unavailable", which would be untrue. Core's settle sweep writes a fallback with reason `not_run`, labelled
**rules (AI did not run)**, for any incident, of any status, detected longer ago than the worker's lookback plus
the deadline. It never changes a stored plan that a person has acted on (the plan is rewritten only while
`remediation_outcome IS NULL AND status = 'open'`).

### Amendment 2: events and the stored record
A diagnosis the AI decided is appended as a `diagnosed` event and a fallback as `diagnosis_fallback`; the shadow
event is still appended in `ai` mode, because the graph's cards read it. The stored record is schema 1 (see
`reasoning/records.py`) and also carries the incident memory's provenance (`cases`, `similar_cases`, ADR-011).

### Amendment 3: both settings must agree
`INCIDENTGPT_DIAGNOSIS_MODE=ai` is read by Core and by the worker, and the worker also needs
`INCIDENTGPT_REASONING=ai`. It refuses to start unless both are set, because a worker that writes diagnoses Core
ignores would look like a working AI and be nothing of the kind.
