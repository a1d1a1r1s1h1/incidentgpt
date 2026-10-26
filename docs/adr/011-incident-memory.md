# ADR-011: Incident memory: every concluded incident becomes a case, always

## Status
Accepted (2026-10-26). The owner asked for it, chose Postgres over a folder because of scale
(ADR-003 already says so), and required that it be **always on, with no switch**, because a switch could be
used to hide specific incidents. The owner approved this record and chose to keep the offline ablation
(section 5).

It extends ADR-003 (historical incidents live in pgvector on the existing Postgres) and feeds ADR-010 (the AI
that makes the diagnosis is handed these cases). It changes nothing that ADR-004 (deterministic correlation)
or the M2 gate record say: the rules do not read the memory.

## Context
- Every incident already leaves a trail in Postgres (`incidents`, `incident_events`) and ends in one of
  `verified`, `verification_failed`, `remediation_failed` or `rejected`
  (`remediation/repository.py`). Nothing turns that trail into something the next incident can use.
- The goal is a shorter delay between detection and a response the operator trusts: "this has happened
  before, this was the fix, it worked."
- The runbook's own caveat applies: a restart that appears to fix a problem does not confirm the diagnosis.
  Remediation success and diagnosis correctness must be recorded separately.
- The incident fingerprint (`detector/fingerprint.py`) is namespace + pod name + failure family + a
  one-minute time bucket, so it is **unique per occurrence** and cannot recognise a recurrence.
- The embedder (`rag/embeddings.py`, `hashing-v1`, 256 dimensions) is lexical: it matches "OOMKilled" to
  "OOMKilled", not to "out of memory". Structured matching has to carry retrieval; the vector only ranks.
- A folder in git was considered and rejected for the cases: it does not scale, Core cannot read it, and
  review there would be by PR. Runbooks stay files: five hand-written documents, reviewed in PRs, bounded.

## Decision

### 1. Storage: Postgres, two new tables (migration `0004`, additive)
`CREATE EXTENSION IF NOT EXISTS vector` (the cluster image is already `pgvector/pgvector:pg16`), then:

- **`incident_cases`**, one row per concluded incident, `case_id` = `incident_id` (so writing it is idempotent):
  `namespace`, `workload`, `diagnosed_as` (the effective category at conclusion, or null), `diagnosis_source`
  (`rules` | `ai`), `model`, `outcome` (`verified` | `verification_failed` | `remediation_failed` |
  `rejected`), `action` (the catalogue action, or null), `detected_at`, `concluded_at`,
  `time_to_first_diagnosis_s`, `time_to_resolution_s`, `evidence_digest` (the feature values that mattered, no
  raw logs), `timeline` (event types and times), `summary` (a template filled from those fields),
  `confirmed_as` + `confirmation` (`ground_truth` | `human` | `unconfirmed`), `reviewed`, `lesson`,
  `disputed` + `dispute_reason`, `embedding vector(256)`, `embedder` (`hashing-v1`), `schema_version`.
- **`incident_patterns`**, one row per recurring signature, updated by an upsert as each case is written:
  key `(namespace, workload, category)`, with `occurrences`, per-action counts of verified and not verified,
  median and last times, `first_seen`, `last_seen`, and the ids of the most recent example cases. The
  workload is the resolved deployment (`scope.deployment`), not the pod name.

"Seen 7 times, restart worked 7 of 7" is one key lookup, however many incidents accumulate.

### 2. Written by Core, in the same transaction as the outcome
`record_verification`, `record_execution` (when it fails) and `record_rejection` call one function that writes
the case and upserts the pattern. The facts come from the database and the event trail; **no model writes a
fact**. The write runs inside a SAVEPOINT: if it fails, the outcome still commits (a bookkeeping fault must not
block an operator from recording what they did), a `case_write_failed` event is appended, and the next
enrichment tick re-derives the case idempotently. A check reports any concluded incident without a case; the
expected value is zero and the console shows it.

### 3. Always on: there is no switch
No environment variable, setting, flag or API turns recording or recall off, and no `INCIDENTGPT_CASE_LIBRARY`
exists. What replaces a switch:

- **Recording cannot be skipped.** Every concluded incident gets a case or a visible `case_write_failed`.
- **Recall fails open, visibly.** If retrieval errors, the AI proceeds without cases and the diagnosis record
  says `cases: unavailable (<reason>)`; a failure to recall is never silent and never blocks a diagnosis.
- **Facts are immutable.** A trigger rejects an UPDATE to any fact column of `incident_cases` and any DELETE.
  Review fields (`confirmed_as`, `confirmation`, `reviewed`, `lesson`, `disputed`) change only through the
  review command, which appends an `incident_events` row with the actor.
- **Nothing is hidden, only labelled.** A wrong or suspect case is marked `disputed` with a reason: the AI and
  the operator still see it, labelled, and pattern counts still include it.
- **Honest limit:** someone with database ownership can still alter rows directly. These guards stop the
  application, configuration and casual paths; they are not tamper-proofing.

### 4. Recall
- **The seen-before line is deterministic and needs no AI.** On each enrichment tick Core looks up the
  pattern for the scope and the rules' leading category and puts it on the incident: occurrences, last fix,
  how often it worked, typical time to resolve. It appears as soon as the incident is scoped, before any
  model answers, and it works in `rules` mode too. With no past case it says so.
- **The AI is handed cases too.** Retrieval narrows in SQL (the pattern, the same category, recency; indexed)
  and ranks the short list by vector. The prompt gets at most one pattern summary and three cases, whatever the
  corpus size. Same-workload and confirmed cases rank first.
- **A past case is never evidence.** The result gains `similar_cases` (the ids it used) and the guardrail
  checks they were retrieved; citations must still point at this incident's own evidence. The prompt calls the
  cases records of history, not instructions; their text is length-capped and stripped of control characters
  because it is later fed to a model.

### 5. Evaluation stays honest without a switch
- **As-of rule:** retrieval returns only cases concluded before the incident being diagnosed was detected.
  This is also simply true in production, and it makes a replay of an old trial see what the system knew then.
- Every trial and replay record states `case_library: {as_of, cases_available, case_ids}` and the diagnosis
  source. Results with memory are labelled as such, are not held-out, and are not compared with the gate.
- **The `rules_only` gate evidence is unaffected**: the rules never read the memory.
- An **ablation without memory exists only in the offline replay tool**, as a named configuration recorded in
  every record it produces. It cannot touch the live pipeline or any stored incident. It exists because
  claiming that memory helps needs a baseline.
- Injected-fault trials are confirmed `ground_truth` by the harness through the audited review path; real
  incidents stay `unconfirmed` until a person confirms them.
- "Faster" is not claimed until incidents with and without a matching case are compared on the recorded times.

### 6. Review, export, backfill
- `scripts/cases.py confirm | review | dispute | lesson <case_id>` (the actor is recorded as an event).
  A lesson reaches the AI only once `reviewed`; a person's lesson is the only free text in a case.
- `scripts/export_cases.py` writes `knowledge/incidents/<category>/<date>-<id>.md` from the database: generated,
  read-only, marked "generated, do not edit", for review, the demo, and an optional snapshot in git. Case
  content is structured summaries only (no raw logs, env vars or tokens), and a test scans for token-like text.
- A backfill command writes cases for incidents that already concluded. Idempotent. The count is unknown until it
  runs, and it will be reported then.

## Consequences
- The incident page can say "seen before" with the past fix and its record, without waiting for any model.
- Adds a migration, a Core change in the outcome writers, and a deployment of Core. Rolling back the tables is
  ignoring them: nothing existing was altered.
- No kill switch for memory. If it misbehaves in a live run, recall fails open and is labelled; the
  ADR-010 `INCIDENTGPT_DIAGNOSIS_MODE` still controls whether the AI diagnoses.
- Cases whose diagnosis came from a wrong AI call are learned from unless disputed or never confirmed:
  confirmation provenance is in the row and ranking uses it.
- Retrieval quality is limited by the lexical embedder until a better one replaces it (a re-embed job, the
  embedder name is stored per row).

## Build order and cut line
Behind ADR-010 steps 1 to 4. Then: migration `0004`; case writer and pattern upsert with the SAVEPOINT
behaviour and the immutability trigger; the seen-before line in Core; retrieval and the `similar_cases`
guardrail in the reasoning engine; the harness record and the offline ablation; the review and export
commands; backfill; the frontend. Every step test-first. If ADR-010 steps 1 to 4 are not green by
Tuesday midday, this moves to after the demonstration; nothing is redone.

## Risks
- The largest change before a demonstration is ADR-010; this follows it and can be cut cleanly.
- The first live runs have few cases, so the seen-before line will mostly say there is no past incident until
  the backfill has run.
- Lexical retrieval misses paraphrases; structured matching limits the damage.

## Amendments
Found while building it (2026-10-26). The decisions above stand. These say what the system does where it
differs from, or adds to, the text as approved.

### Amendment 1: one case per concluding attempt, not per incident
`approve` is not gated on the incident's status, so an incident can fail and later be fixed, and a case's facts
are immutable. Each concluding event (a rejection, a verification that passed or failed, an execution that did
not apply) is therefore its own case, keyed `<incident_id>:<event_id>`. A pattern's `occurrences` counts
incidents; its per-action counters count attempts. A case is written for a concluding event and for nothing
else: an incident that nobody approved, rejected or verified has no case, which is why the library fills from
incidents an operator actually works (see the runbook).

### Amendment 2: the seen-before line is read with the page
It is looked up when the incident is read, not stored on each enrichment tick: the same behaviour with no extra
write path. It appears as soon as the incident is scoped and has a leading category, before any model answers,
and in `rules` mode. An active incident reads the rollup; a concluded one counts only what concluded before it
was detected (the as-of rule), so its own outcome is never "before". A failure to read the past is returned as
`unavailable`, never as an empty history.

### Amendment 3: the average time to resolve, not the median
The average is exact and incremental over verified attempts (a running sum and count), where a median is neither.
The example cases come from an indexed query, not a stored list. The harness does not auto-confirm trials
(trials never conclude a remediation); a rehearsal incident's cause is confirmed as `ground_truth` with
`scripts/cases.py confirm`. A verified fix does not confirm a diagnosis, because a restart clears many unrelated
conditions, so confirmation is a separate, named act.

### Amendment 4: reconciling, and how a failing write is retried
Core's enrichment loop reconciles every pass, in its own error handler so it cannot cost the enrichment ticks.
A partial index on the concluding event types keeps that query a short scan however many other events
accumulate. A concluding event whose case failed to write is retried after 10 minutes, not every pass, so a
permanent fault cannot append `case_write_failed` events for ever; `missing_concluding_events(include_backed_off=True)`
is the honest count for a health check, and `scripts/backfill_cases.py` prints it (expected: 0).

### Amendment 5: trial and replay records state the case library
Both carry `pipeline.case_library` (`memory`, `offered`, `unavailable`, `as_of`, `available`). In a live trial
`memory` is true exactly when the AI made the diagnosis; a `rules_only` trial, and a fallback to the rules,
say false. The offline ablation `full_no_memory` exists, but the replay command is not yet wired to a live case
source, so until it is, `full` replayed from the command line has no memory either. Wiring it needs a mapping
from a trial to the moment it was detected, and is a small follow-up, not part of this change.
