# IncidentGPT — Technical Design Specification (v1.0)

## Context

IncidentGPT is an AI-assisted Kubernetes incident diagnosis system. The
motivating problem: engineers manually correlate logs, metrics, traces,
deployment history, and Kubernetes events during an outage to find root
cause — a slow, error-prone process. This project builds a system that
performs that correlation automatically, reasons over the evidence with
an LLM grounded in operational knowledge (runbooks, historical
incidents), and recommends (and, after human approval, executes) a
bounded set of remediation actions — then evaluates whether this
telemetry-aware, AI-assisted approach measurably beats traditional
rule-based monitoring on root-cause accuracy, diagnostic time, false
diagnosis rate, and remediation effectiveness.

**Trajectory**: this starts as a solo capstone (one semester, ~3-4
months) and is expected to evolve into a real system afterward. Every
design decision below was made to be defensible in a thesis evaluation
*and* to leave clean seams for later growth (more LLM providers, a
larger RAG corpus, a bigger remediation catalog, autonomous execution)
without requiring a rewrite. Depth is intentionally concentrated in the
**Context Builder, Correlation Engine, Reasoning Engine, and Evaluation
Harness** — these are the actual research contribution. Remediation and
RAG breadth are deliberately kept thin in v1.

**What the contribution actually is** (not "connected an LLM to
Kubernetes"): IncidentGPT constructs topology-aware, temporally
correlated evidence from multiple observability signals; ranks
explainable root-cause hypotheses using deterministic (and eventually
learned) correlation; and uses retrieval-augmented LLM reasoning to
validate those hypotheses, explain the evidence, and recommend
controlled remediation — with every stage separately measurable.

---

## Scope: v1 vs. Phase 2

| Capability | v1 (semester) | Phase 2 (post-thesis) |
|---|---|---|
| Telemetry collection (metrics/logs/traces/events/deploys) | Full | — |
| Incremental incident detection + context building | Full | — |
| Deterministic correlation (rule signatures) | Full | — |
| Learned correlation (GBT classifier) | Built once enough trial data exists | Ongoing improvement |
| LLM reasoning (confirm/alternate/propose/abstain) | Full | — |
| RAG: runbooks corpus | Full (hand-authored, versioned) | Expanded |
| RAG: historical incidents corpus | Full (verified-only ingestion) | Larger corpus, richer precedent ranking |
| RAG: security advisories corpus | Stub / placeholder ingestion path | Built out |
| LLM provider abstraction | Interface + one adapter implemented | Additional adapters (OpenAI, local models), live comparison |
| Remediation catalog | 4 actions: restart_pod, rollback_deployment, scale_replicas (bounded, up), cordon_node (optional/stretch) | Larger catalog |
| Remediation execution | Human-approval-gated only | Possibly narrower auto-approval for very low-risk actions |
| Policy engine | Hand-written typed Python rules, fail-closed | Optional OPA/Rego backend behind same interface |
| Evaluation harness | Live experiment mode + offline replay mode, core metrics, negative controls, one unknown-fault test | Anchoring-order ablation, larger trial counts |
| Anchoring-sensitivity ablation | **Explicitly out of scope**, stretch only if time remains | Primary if pursued |

---

## Architecture Overview

```
Detect → Build Context → Correlate → Reason (+RAG) → Plan Remediation
   → Policy Gate → Human Approval → Execute → Verify
                                                  │
                                                  ▼
                                      Evaluation Harness (live + replay)
```

Deployable units (deliberately few — most components are internal
Python packages within one service, not separate microservices):

1. **IncidentGPT Core** (FastAPI, monolith-but-modular) — Detector,
   Context Builder, Correlation Engine, Reasoning Engine, RAG,
   Remediation Planner, Policy Engine, Verification. Internal package
   boundaries enforce isolation; no network hops between them.
2. **Watcher** — standalone process, different lifecycle (continuous
   K8s API watch), pushes structured events into Postgres.
3. **Evaluation Harness** — standalone CLI/service, different lifecycle
   (offline/on-demand batch runner), drives Chaos Mesh and scores
   results.
4. **Infra** (not custom code): Prometheus, Loki, Tempo, Postgres+pgvector,
   Chaos Mesh.
5. **Frontend** — thin UI for approval gate + incident/diagnosis views.

---

## Component Responsibilities

### Watcher
Watches **Pods** (containerStatuses, restartCount, `waiting.reason`,
`lastState.terminated.reason`), **Events** (FailedScheduling, BackOff,
FailedMount, Unhealthy, and other warnings), **Deployments**, and
**ReplicaSets** via the K8s Python client watch API. Persists every
observed state change into a single generalized `k8s_resource_events`
table in Postgres (see Data Model) since API-server event retention
(~1hr) is too short to rely on directly, and pod-state changes
(OOMKilled, CrashLoopBackOff) are not themselves Events — without this
persistence they'd be observable live but not reproducible later for
replay/evaluation. This is what
makes OOMKilled / CrashLoopBackOff / ImagePullBackOff / ErrImagePull /
CreateContainerConfigError detectable — these surface through pod
status, not just Event reasons.

**Triggering, not polling**: on a row matching a trigger condition
(e.g. `reason=OOMKilled`), the Watcher POSTs a small normalized
trigger payload to an internal FastAPI endpoint
(`POST /internal/incidents/trigger`) on IncidentGPT Core, in addition
to persisting the row. Persistence and triggering are separate
concerns — Postgres is the durable record, the POST is just the
wake-up signal. No message broker (Kafka/RabbitMQ) in v1 — an internal
HTTP call is sufficient at this scale and keeps the deployable count
down.

### Incident Detector
Receives triggers from two independent sources — Prometheus
Alertmanager webhooks and the Watcher's internal POST above — which
may both fire for the *same* underlying fault. To avoid opening
duplicate incidents, every trigger is reduced to an
**`incident_fingerprint`** (`namespace + workload + failure-family +
time-bucket`); if an **open** incident already exists with the same
fingerprint, the trigger enriches that incident instead of creating a
new one. Only a genuinely new fingerprint opens an `incidents` row
(`detected_at`, `status=open`).

Once open, the Detector computes **scope**: not just the alerting pod,
but its place in two joined graphs —
- **Application Dependency Graph** (derived from Tempo trace call
  graphs — who actually calls whom)
- **Infrastructure Topology Graph** (K8s metadata: Service →
  EndpointSlice → Pod → ReplicaSet → Deployment, resolved via
  `ownerReferences`; Pod → Node directly)

so infra-level faults (e.g. a bad node, reached via Pod → Node) can be
traced up to the application dependency they affect, and scope
includes upstream/downstream services, not just the symptomatic pod.

### Context Builder (incremental, not batch-and-wait)
At detection (T=0), builds an **initial** context from a short lookback
(e.g. T−10m→T) immediately, scoped to the incident's topology, joining
metrics/logs/traces/events/deploy-history by shared keys (pod UID,
trace ID, node name) — not concatenated blobs. Produces a structured
**evidence summary** (`oom_killed_count`, `cpu_throttled_pct`,
`p99_latency_delta`, `error_rate_delta`, `recent_deploy_diff`,
`dependency_error_correlation`, etc.), each feature carrying
`evidence_refs` pointing at raw source records for traceability. Raw
payloads are *not* inlined into the evidence summary — kept separate
and referenced.

Re-enriches at T+30s/60s/120s ticks, updating the evidence summary as
new telemetry arrives. The full T−10m→T+2m window is reserved for the
Evaluation Harness's final scoring, not for live-response latency.

**Immutable Evidence Snapshot**: when an incident reaches the
evaluation pipeline, freeze the full evidence set (`metrics.json`,
`logs.jsonl`, `traces.json`, `k8s_resource_events.jsonl`,
`evidence_summary.json`, `topology.json`) under a `snapshot_id` (e.g.
`EVT-0042-v1`), stored with a content hash. (One file per store,
matching the Watcher's consolidated `k8s_resource_events` table —
there is no separate deployment-history file, since deployment/
ReplicaSet changes are just rows in that same table.)
Postgres keeps only the snapshot reference + hash, not the raw content
inline. This exists because live source stores (Loki/Tempo/Prometheus)
have finite retention and re-querying them later would not reliably
reproduce what IncidentGPT actually saw — offline replay and ablation
comparisons require every pipeline configuration to see **exactly** the
same frozen input.

### Correlation Engine
Deterministic rule signatures score each canonical failure category
against the evidence summary, producing a **`hypothesis_score`**
(explicitly not called "confidence" — it's an unnormalized scoring
function, not a calibrated probability):

- **Memory exhaustion**: `oom_killed_count > 0` + memory usage climbing to limit
- **CPU throttling**: high `cpu_throttled_pct`, CPU pinned at limit, degraded latency without errors
- **Network latency**: high `p99_latency_delta`, trace spans show wait time not compute time
- **Failed deployment**: `recent_deploy_diff` present in-window + error/crash spike correlated to deploy timestamp
- **Dependency outage**: `dependency_error_correlation` true — errors originate downstream

Output: ranked list `[{category, hypothesis_score, supporting_evidence_refs}]`.
A `top_score < θ` result is `NO_DIAGNOSIS`/abstain rather than a forced
weak guess. **`θ` is tuned during development and frozen before the
held-out evaluation set is run** — choosing it after seeing test
results would invalidate the negative-control/false-positive metric.

**Learned correlation (added once enough trial data exists)**: a
gradient-boosted-tree classifier over the same tabular evidence
features, trained/evaluated with **held-out scenarios/conditions**
(e.g. train on 100/300/500ms network delay, test on 750ms; train on
payment-service faults, test on inventory-service faults) — never a
random split of near-identical repeated trials, which would
overstate accuracy by testing on near-duplicates of training data.

Correlation **re-runs on every enrichment tick**, not just once — new
evidence can reorder hypotheses (e.g. a weak memory-exhaustion lead at
T+0 can be overtaken by dependency-failure evidence arriving at T+30s).

### Reasoning Engine + RAG
**Retrieval (two-path, not hypothesis-filtered alone)**: hypothesis-
guided retrieval (top documents matching the Correlation Engine's
leading categories) **plus** a global semantic-fallback retrieval
across the whole corpus — so a wrong correlation lead can't prevent the
LLM from ever seeing the correct runbook, and `propose_new` has a real
chance of succeeding. Also always retrieves top-k matching **verified**
historical incidents for precedent.

Corpus (pgvector on the same Postgres instance — no separate vector DB):
- **Runbooks** — hand-authored, versioned (`knowledge_version`), chunked by subsection, tagged by `failure_category`
- **Historical incidents** — ingested only after `diagnosis_verified = true`, tagged with full provenance
- **Security advisories** — stub ingestion path in v1

**LLM input**: incident scope, evidence summary (not raw dumps),
ranked hypotheses with `hypothesis_score`, retrieved runbook/historical
chunks. The LLM may request a specific `evidence_ref` via a scoped
`get_evidence(incident_id, evidence_ref)` **tool** — never arbitrary
Loki/Tempo/Postgres/K8s queries. Capped at 3-5 drill-down calls per
reasoning cycle. Boundary: `LLM → Evidence Retrieval Tool →
Authorization + Incident Scope Check → Evidence Store`.

**LLM output** (structured, tool-call enforced):
```json
{
  "decision": "confirm_candidate | select_alternate | propose_new | abstain",
  "selected_hypothesis": "memory_exhaustion",
  "supporting_evidence": ["k8s_event:891", "pod_status:checkout-7d8f:14"],
  "contradictory_evidence": [],
  "alternative_hypothesis": "bad_deployment",
  "reasoning_confidence": 0.91,
  "needs_more_data": false
}
```
`reasoning_confidence` is explicitly a **self-reported model score**,
not a calibrated probability — calibration against empirical outcomes
is a separate evaluation dimension once enough labeled trials exist.

**Grounding guardrails** (enforced outside the model, never trusted
from the prompt alone):
- Every ID in `supporting_evidence`/`contradictory_evidence` is
  validated post-hoc against the Incident Context's real
  `evidence_refs`; a citation to a non-existent ref is rejected as a
  hallucination, not silently accepted.
- The model never outputs a remediation action directly (see
  Remediation Planner below) — diagnosis and remediation are separate
  stages so correctness of each is separately measurable.

**Abstention loop**: `needs_more_data: true` feeds back into context
enrichment — the pipeline waits for the next tick, re-runs
**correlation** (not just the LLM), and re-asks with more evidence,
rather than forcing a premature answer.

### Remediation Planner
Deterministic-first: category → candidate action(s) via a fixed lookup
table, enriched by the RAG runbook's "known remediations" section. The
LLM is used narrowly here only to pick among multiple viable candidates
or derive parameters (e.g. target replica count) — never to invent an
action outside the catalog. Output:
```json
{"action": "restart_pod", "target": "checkout-7d8f", "parameters": {}, "rationale": "...", "risk_level": "LOW"}
```

**v1 action catalog**:

| Action | v1 | Risk |
|---|---|---|
| restart_pod | Yes | Low |
| rollback_deployment | Yes | Medium |
| scale_replicas (up, bounded) | Yes | Low/Medium |
| cordon_node | Optional/stretch | High (blast radius beyond the original service) |

**`rollback_deployment` is a defined operation, not `kubectl rollout
undo`**: identify the previous known-good ReplicaSet/revision →
recover its pod-template spec → generate a bounded patch → Policy
Engine checks → Kubernetes server-side dry-run → human approval →
patch the Deployment via the K8s Python client with structured,
typed parameters. The Execution Service never shells out to `kubectl`;
it always goes through the API client so every step is inspectable
and diffable before it's applied.

### Policy Engine
Hand-written, typed Python (no OPA/Rego in v1 — it would add a second
language/runtime and deployment/versioning overhead without advancing
the research question). Interface designed so an OPA backend could
replace the implementation later without changing callers:
```
PolicyEngine (interface)
  ├── PythonPolicyEngine   ← v1
  └── OPAPolicyEngine      ← future
```
```python
class RemediationPolicy:
    def evaluate(self, incident, remediation_plan) -> PolicyDecision: ...
```
```json
{"allowed": true, "violations": [], "risk_level": "LOW", "requires_approval": true}
```
Pipeline of independent checks, run in order:
```
action_catalog → namespace_policy → scope_policy → blast_radius
  → rate_limit → parameter_bounds → rbac_validation → k8s dry-run
```
**Fails closed** in every ambiguous case: unknown action → DENY,
unknown target → DENY, missing parameter → DENY, policy error → DENY,
dry-run failure → DENY. Never silently falls back to allowing an
action.

### Human Approval Gate
Shows the plan, rationale, risk level, and dry-run result. Approve/
reject captured with approver identity + timestamp. No auto-retry, no
auto-escalation to a more aggressive action if rejected or if
remediation fails verification — that is flagged for human re-review,
not automated, since auto-escalation would undermine the auditable,
bounded nature of the system.

### Execution Service
Applies the approved action via the K8s API using a scoped RBAC service
account with least privilege — can only perform catalog actions on
in-scope resources.

### Verification
**Symptom-specific**, comparing the *triggering evidence* before and
after remediation — not a generic health check:
```json
{"remediation_verified": true, "verification_window_seconds": 120,
 "trigger_signal_recovered": true, "new_critical_alerts": false}
```
Includes the negative case: original symptom improved but a new
critical symptom appeared → `remediation_verified = false`. This
prevents, e.g., a remediation "fixing" latency by taking the service
offline.

**Critical distinction carried through the whole design**:
`diagnosis_verified` and `remediation_verified` are separate fields. A
successful remediation does not retroactively prove the diagnosis was
correct (a restart can mask many unrelated problems). For Chaos Mesh
trials, `diagnosis_verified` comes directly from the injected ground
truth; for organically observed incidents, it requires explicit
engineer validation. Only diagnoses with `diagnosis_verified = true`
are eligible to enter the historical-incidents RAG corpus.

### Evaluation Harness
Two explicit modes:

**Live experiment mode**:
```
Experiment Definition → Baseline health check → Inject fault
  → Record ground truth → IncidentGPT operates live
  → Optional approved remediation → Verification
  → Freeze evidence snapshot → Score results
```

**Offline replay mode**:
```
Frozen Evidence Snapshot → Pipeline Configuration → Run diagnosis
  → Store result → Compare against Ground Truth
```
Replay against a frozen snapshot is what makes the ablation comparison
feasible in a semester — each configuration sees an identical frozen
input, without re-running the (slow, physical) chaos experiment per
configuration. **Each configuration's input is precisely defined** so
the comparison isolates one variable at a time, not several at once:

| Configuration | Input to the scoring stage |
|---|---|
| Rules-only | `evidence_summary` → rules |
| LLM-only | `evidence_summary` → LLM (no hypotheses, no RAG) |
| LLM+RAG | `evidence_summary` + retrieved knowledge → LLM (no hypotheses) |
| Rules+LLM | `evidence_summary` + ranked hypotheses → LLM (no RAG) |
| Full IncidentGPT | `evidence_summary` + ranked hypotheses + RAG → LLM |
| ML+LLM (Phase 14+) | `evidence_summary` + ML-ranked hypotheses + RAG → LLM |

Every configuration receives the same structured `evidence_summary` —
never raw logs for one condition and structured evidence for another,
which would confound the comparison.

**Experiment catalog**: one parameterized template per failure
category (varied magnitude/target, not a single fixed recipe), plus
**negative controls** (no fault injected — tests whether IncidentGPT
resists diagnosing something merely because it was asked to
investigate; a confident diagnosis here is a serious failure, not a
minor one) and **one unknown-fault trial** (e.g. a DNS-related failure
outside the taxonomy, to exercise `propose_new`/`abstain` — this tests
whether the hybrid architecture handles novel incidents, without
claiming one held-out fault proves universal zero-shot detection).

**Label normalization**: ground truth carries a `taxonomy_status`
(`known` vs. `unknown_to_rules`) and an `acceptable_labels` list, not
just one literal string — because the unknown-fault trial intentionally
allows `propose_new`, and a correct free-form diagnosis (e.g. "DNS
resolution failure") must not be scored wrong merely because it doesn't
match a literal ground-truth string (e.g. `dns_failure`):
```json
{"ground_truth_category": "dns_failure", "taxonomy_status": "unknown_to_rules",
 "acceptable_labels": ["dns_failure", "dns_resolution_failure"]}
```
Diagnoses are normalized against `acceptable_labels` before computing
accuracy.

**Provenance**: every trial result records fault definition, evidence
snapshot ID, pipeline configuration + component versions
(`correlation_version`, `prompt_version`, `runbook_version`,
`retrieval_config_version`), LLM provider/model/temperature, and
result — sufficient to reproduce any reported number.

---

## Metrics

**Diagnosis**: Correlation Top-1 Accuracy, Reasoning RCA Accuracy,
Misdiagnosis Rate, False Positive Rate (on negative controls),
Abstention Rate.

**Time**: Time to Detection, Time to First Diagnosis, Time to
Converged Diagnosis, Time to Recommended Remediation, Time to Recovery
— reported as **separate** numbers so slow Alertmanager detection
doesn't get misattributed as IncidentGPT being slow. **Time to
Converged Diagnosis** is formally defined as: the timestamp of the
first diagnosis after which the selected diagnosis remains unchanged
through all remaining enrichment ticks for that incident.

**Remediation**: Recommendation Accuracy, Policy Rejection Rate,
Execution Success Rate, Remediation Effectiveness — reported
separately (not one blended "accuracy" number).

**Confidence calibration**: reliability bins (predicted score vs.
empirical correctness) for both `hypothesis_score` and
`reasoning_confidence` — the primary calibration metric, more
interpretable at small sample sizes than a single number. **Brier
score is not computed directly on `hypothesis_score`**, since it is an
unnormalized rule score, not a probability — Brier requires either
calibrating/normalizing the score into an estimated probability first,
or, if left raw, limiting analysis to discrimination/reliability-by-
score-band rather than a Brier number. `reasoning_confidence` (already
a 0-1 self-reported LLM value) can use Brier score as a secondary
metric alongside the reliability bins.

**Comparison conditions** (via offline replay against identical
snapshots): rules-only, LLM-only, LLM+RAG, rules+LLM, full
IncidentGPT, and (once enough trials exist) ML+LLM. Primary comparison
for the thesis: traditional rules vs. LLM-using-telemetry vs. full
IncidentGPT.

**Dataset discipline**: report accuracy with confidence intervals
given likely small N (tens of trials per category) — use a **Wilson
interval**, not a normal approximation, for these small binary-outcome
samples. Hold out specific conditions (a delay magnitude, a target
service) for headline numbers rather than random splits of
near-duplicate trials.

---

## Security Boundaries

- LLM never queries telemetry/state stores directly — only via the
  scoped, capped `get_evidence()` tool.
- Remediation actions are a closed enum with typed parameters, never
  free-text shell/kubectl — the LLM cannot express an action outside
  the catalog.
- Policy engine fails closed on any ambiguity or error.
- Execution uses a least-privilege scoped RBAC service account, not
  cluster-admin.
- All remediation requires explicit human approval (identity +
  timestamp logged) — no autonomous execution in v1.
- Full audit trail via the append-only `incident_events` table: every
  stage transition (detected → context_built → correlated → diagnosed
  → recommended → approved/rejected → remediated → verified) is
  recorded.

---

## Data Model (Postgres)

- `incidents` — `incident_id`, `status`, `detected_at`, `scope`
  (namespace/service/pods), JSONB: evidence pointers, correlation
  result, diagnosis, remediation plan/outcome, `evidence_snapshot_id`,
  `snapshot_hash`.
- `incident_events` — append-only audit trail (application-layer
  enforced, no updates/deletes): `event_id`, `incident_id`,
  `event_type` (detected/context_built/correlated/diagnosed/
  recommended/approved/rejected/remediated/verified), `occurred_at`,
  `actor_type` (system/human), `actor_id`, `payload` (JSONB).
- `k8s_resource_events` — single generalized Watcher output table:
  `timestamp`, `resource_kind` (Pod/Event/Deployment/ReplicaSet),
  `namespace`, `resource_name`, `resource_uid`, `event_type`, `reason`,
  `observed_state` (JSONB — e.g. containerStatuses snapshot), and
  `resource_version`. One table, not separate `k8s_events` /
  `deployment_history` tables — pod status transitions (OOMKilled,
  CrashLoopBackOff) and deployment/replicaset changes are all just
  differently-typed rows here, which keeps the Watcher's write path
  and the replay/query path uniform.
- `knowledge_corpus` (pgvector) — embeddings + metadata:
  `source_type`, `failure_category`, `incident_id` (if applicable),
  `diagnosis_verified`, `remediation_verified`, `created_at`,
  `knowledge_version`.
- Evidence snapshots stored as files (`datasets/snapshots/`), referenced
  by ID + hash from `incidents`.

---

## Technology Choices

- **Backend**: Python **modular monolith** using FastAPI — IncidentGPT
  Core is one deployable with internal package boundaries (detector,
  context, correlation, reasoning, rag, remediation, policy,
  verification); Watcher and Evaluation Harness are the only
  separately deployable processes, each because they have genuinely
  different lifecycles (continuous K8s watch; offline batch runner).
- **K8s interaction**: Kubernetes Python client (watch API for Watcher,
  standard API for detection/remediation/dry-run).
- **Observability stack**: Prometheus (metrics), Loki (logs), Tempo
  (traces) — one coherent open-source vendor (Grafana LGTM-lite),
  minimizing integration glue code for a solo build.
- **State/canonical store**: Postgres, with **pgvector** for the RAG
  corpus (avoids standing up a separate vector DB).
- **Chaos injection**: Chaos Mesh as primary, supplemented by scripted
  faults (bad deployments, config errors, dependency outages) that
  Chaos Mesh doesn't natively express.
- **LLM**: provider-agnostic abstraction layer; one adapter
  (Claude via the Messages API) implemented for v1; OpenAI/local-model
  adapters are Phase 2.
- **Policy**: hand-written typed Python behind a `PolicyEngine`
  interface (OPA is a future swap-in, not a v1 dependency).
- **Cluster target**: **kind** for development and controlled
  evaluation — lightweight, disposable, CI-friendly, and makes
  repeated Chaos/evaluation environment resets trivial. Architecture
  remains portable to standard Kubernetes clusters (nothing kind-
  specific in the design).

---

## Repository Structure (monorepo)

```
incidentgpt/
├── apps/
│   ├── core/incidentgpt/
│   │   ├── detector/ context/ correlation/ reasoning/
│   │   ├── rag/ remediation/ policy/ verification/ api/
│   ├── watcher/
│   └── evaluation/
│       ├── experiments/ replay/ scoring/ reports/
├── frontend/
├── knowledge/
│   ├── runbooks/{memory_exhaustion,cpu_throttling,network_latency,failed_deployment,dependency_outage}/
│   └── schemas/
├── faults/
│   ├── chaos-mesh/
│   └── scripted/
├── infra/
│   ├── kubernetes/ helm/ observability/ postgres/
├── tests/
│   ├── unit/ integration/ scenarios/
├── datasets/snapshots/
├── docs/
│   ├── architecture/ experiments/ adr/
└── .github/workflows/
```

**ADRs to write early** (documents the decisions already locked in this
spec, useful for the capstone report with little extra effort):
`ADR-001` Python-first architecture · `ADR-002` LGTM observability stack
· `ADR-003` pgvector for RAG · `ADR-004` deterministic correlation
before ML · `ADR-005` human-approved remediation · `ADR-006`
provider-agnostic LLM interface.

---

## Explicit Limitations (state up front, not just in the thesis text)

- Chaos Mesh ground truth is **synthetic** — excellent for controlled
  comparison, but does not by itself establish equivalent performance
  on arbitrary real production incidents. Conclusions should be scoped
  to "evaluated incident classes in a controlled environment."
- Single-cluster generalization is untested.
- LLMs exhibit measurable order/anchoring bias even under explicit
  instruction not to; the four-outcome decision contract mitigates but
  does not eliminate this (full ablation deferred to Phase 2).
- LLM API responses are non-deterministic even at low temperature; a
  subset of trials should be repeated to measure diagnosis variance.
- `kind`'s multi-node clusters are containers sharing one physical
  host, with limited isolation between "nodes" — fine for the
  controlled topology experiments here, but this is part of why
  `cordon_node` stays stretch work, and results should not be read as
  demonstrating realistic multi-host node-failure behavior.

---

## Build Order

The system is built bottom-up, AI last. The first end-to-end milestone
deliberately contains **zero AI** — it proves the evidence/correlation
pipeline is sound before the LLM/RAG/remediation layers (which are
harder to evaluate in isolation) are added on top of it.

```
Phase 0  — Repository + environment
Phase 1  — Kubernetes demo application
Phase 2  — Prometheus / Loki / Tempo
Phase 3  — Watcher
Phase 4  — Incident Detector
Phase 5  — Context Builder
Phase 6  — 2 deterministic RCA rules (memory_exhaustion, cpu_throttling)
Phase 7  — One Chaos experiment (memory exhaustion)
Phase 8  — Evaluation Harness (live mode, RCA accuracy only)
─────────────────────────────────────────────────────────
FIRST END-TO-END MILESTONE — no AI, no RAG, no remediation
─────────────────────────────────────────────────────────
Phase 9  — LLM Reasoning Engine
Phase 10 — RAG (runbooks + retrieval)
Phase 11 — Remaining failure classes (network_latency, failed_deployment,
            dependency_outage) + negative controls + unknown-fault trial
Phase 12 — Remediation (Planner + Policy Engine + Approval + Execution + Verification)
Phase 13 — Offline replay mode + ablation comparisons
Phase 14 — Learned (ML) correlation
```

**Standing rule from here on**: every proposed feature must answer
*"does this improve the research question, enable an experiment, or
make the existing system safer/reproducible?"* — if not, it goes in
Phase 2 (post-thesis), not into the current build.

**Before any git action**: the current `Z:\IncidentGPT` directory is
empty, and the `.git` visible from it is actually rooted at `Z:\`,
tracking an unrelated repo (`GenAIModelDevelopment`) alongside personal
files. A properly scoped `git init` for IncidentGPT needs explicit
confirmation before Phase 0 begins.

---

## Implementation Plan — Vertical Slice (Phases 0–8)

Detailed breakdown of the first end-to-end milestone, as GitHub-issue-
sized tasks with acceptance criteria and dependencies. Each phase is a
milestone; each numbered item within it is one issue/PR-sized unit of
work.

### Phase 0 — Repository + environment
*Depends on: nothing.*

- **0.1** Init a properly scoped git repo at `Z:\IncidentGPT` (confirm
  with user first, per above). Scaffold the monorepo directory
  structure from the Repository Structure section.
  *Acceptance*: `git status` is clean inside `Z:\IncidentGPT` only;
  no drive-root `.git` involvement.
- **0.2** Write `ADR-001` (Python-first) through `ADR-006`
  (provider-agnostic LLM interface) as short markdown files in
  `docs/adr/`.
  *Acceptance*: 6 ADR files exist, each states context/decision/
  consequences in <1 page.
- **0.3** Python project scaffolding for `apps/core/incidentgpt`,
  `apps/watcher`, `apps/evaluation` (pyproject/poetry or uv, one
  virtualenv strategy for the monorepo, lint/format config).
  *Acceptance*: `pytest` runs (even with zero tests) in all three
  app directories from repo root via one command.
- **0.4** `infra/kubernetes`: kind cluster config (`kind-config.yaml`)
  bringing up a cluster with enough nodes to make node-level topology
  meaningful later (2+ worker nodes).
  *Acceptance*: `kind create cluster --config infra/kubernetes/kind-config.yaml`
  succeeds; `kubectl get nodes` shows expected node count.

### Phase 1 — Kubernetes demo application
*Depends on: 0.4.*

- **1.1** Deploy a small multi-service demo app into the kind cluster
  with a real dependency chain (e.g. `checkout → payment`,
  `checkout → inventory`) so the Application Dependency Graph has
  something real to derive from later. Simple HTTP services are
  sufficient — no need for business logic depth.
  *Acceptance*: `checkout` pod can call `payment` and `inventory`
  over in-cluster DNS; a manual `curl` from inside the cluster
  succeeds end-to-end.
- **1.2** Instrument the demo app with OpenTelemetry SDK (auto-
  instrumentation is fine) emitting traces for the above call chain.
  *Acceptance*: a manual trace export (even to stdout) shows spans
  for `checkout → payment` and `checkout → inventory`.
- **1.3** Set resource requests/limits on the demo app's memory-
  exhaustion target service deliberately low, so Phase 7's chaos
  experiment has something realistic to push against.
  *Acceptance*: documented in the service's manifest with a comment
  explaining the intentional limit.

### Phase 2 — Prometheus / Loki / Tempo
*Depends on: 0.4.*

- **2.1** Deploy Prometheus (`infra/observability`, e.g. via the
  kube-prometheus-stack Helm chart) scraping the demo app + node
  metrics.
  *Acceptance*: Prometheus UI/API returns `container_memory_working_set_bytes`
  and `container_cpu_usage_seconds_total` for the demo app's pods.
- **2.2** Deploy Loki + a **Grafana Alloy** DaemonSet (not Promtail,
  which reached end-of-life in March 2026 and is no longer the
  supported client) scoped to the demo app's namespace.
  *Acceptance*: a Loki query for the demo app's namespace returns log
  lines within seconds of the pod emitting them.
- **2.3** Deploy Tempo, point the demo app's OTel exporter at it.
  *Acceptance*: a Tempo query by trace ID returns the spans emitted in
  1.2.
- **2.4** Deploy Alertmanager with one alert rule (e.g. memory usage
  ratio > 90%) wired to a webhook receiver stub (can be a no-op HTTP
  endpoint for now — Phase 4 will consume it for real).
  *Acceptance*: manually forcing high memory usage on the demo app
  fires the alert and the webhook receiver logs receipt.

### Phase 3 — Watcher
*Depends on: 0.3, 0.4.*

- **3.1** Postgres deployment (`infra/postgres`) with the
  `k8s_resource_events` table (schema from Data Model section)
  migrated in.
  *Acceptance*: table exists with correct columns/types; a manual
  `INSERT`/`SELECT` round-trips.
- **3.2** Watcher process: K8s Python client watch on Pods in the demo
  app's namespace, writing `resource_kind=Pod` rows on every
  containerStatus change (including `waiting.reason`,
  `lastState.terminated.reason`, `restartCount`) into
  `k8s_resource_events`.
  *Acceptance*, two distinct cases (deleting a pod does **not** the
  same thing as crashing its container — a Deployment-managed pod
  deleted via `kubectl delete pod` is replaced by a new Pod with a
  different UID, not a restart):
  1. `kubectl delete pod` on a demo-app pod produces a DELETE row for
     the old Pod UID and an ADD row for the replacement Pod (new UID).
  2. Crashing the process inside a container (e.g. `kubectl exec ...
     kill 1`) produces a row against the **same** Pod UID with
     `restartCount` incremented.
- **3.3** Extend Watcher to watch Events (FailedScheduling, BackOff,
  FailedMount, Unhealthy, other Warnings), Deployments, and
  ReplicaSets, writing to the same table with the appropriate
  `resource_kind`.
  *Acceptance*: a deliberately bad deployment (bad image tag) produces
  `ImagePullBackOff`/`ErrImagePull`-reflecting rows.
- **3.4** Unit tests for the Watcher's event-to-row mapping logic
  (given a fake K8s watch event, assert the row written matches
  expected fields) — these don't need a real cluster.
  *Acceptance*: `pytest apps/watcher/tests` passes with fake/mocked
  K8s API responses covering at least OOMKilled, CrashLoopBackOff,
  and FailedScheduling.

### Phase 4 — Incident Detector
*Depends on: 2.4, 3.2.*

- **4.1** `incidents` table migration (schema from Data Model
  section, JSONB columns included).
  *Acceptance*: table exists; manual insert/select round-trips.
- **4.2a** `POST /internal/incidents/trigger` endpoint on IncidentGPT
  Core; wire the Watcher to call it on trigger-worthy rows (e.g.
  `reason=OOMKilled`) in addition to its Postgres write, and wire the
  Alertmanager webhook (2.4) to call the same endpoint.
  *Acceptance*: both the Watcher and a manually-fired Alertmanager
  webhook successfully reach the endpoint with a normalized payload
  shape.
- **4.2b** `incident_fingerprint` computation
  (`namespace + workload + failure-family + time-bucket`) and
  dedup logic: on trigger, compute the fingerprint; if an open
  incident with that fingerprint exists, enrich it instead of opening
  a new one; otherwise open a new `incidents` row (`status=open`,
  `detected_at`).
  *Acceptance*: firing both the Alertmanager alert and an OOMKilled
  Watcher trigger for the *same* pod within a short window produces
  exactly **one** `incidents` row, not two.
- **4.3** Infrastructure Topology Graph construction: given a pod,
  resolve Service → EndpointSlice → Pod → ReplicaSet → Deployment via
  `ownerReferences`, and Pod → Node directly.
  *Acceptance*: unit test with a mocked K8s API returns the correct
  chain (including the ReplicaSet hop) for a known fixture pod.
- **4.4** Application Dependency Graph construction: derive
  service-to-service edges from Tempo trace data (query spans in a
  time window, extract caller/callee service names).
  *Acceptance*: querying Tempo for a window containing the 1.2 traces
  yields edges `checkout→payment` and `checkout→inventory`.
- **4.5** Scope computation: combine 4.3 + 4.4 to produce the
  incident's `scope` (affected namespace/services/pods, including
  upstream/downstream), written into the `incidents` row.
  *Acceptance*: an incident opened on the `payment` pod includes
  `checkout` in scope (as an upstream caller) via the dependency graph.

### Phase 5 — Context Builder
*Depends on: 2.1, 2.2, 2.3, 4.5.*

- **5.1** Initial context build: given an incident's scope and
  `detected_at`, query Prometheus/Loki/Tempo for the T−10m→T window,
  scoped to that topology.
  *Acceptance*: given a real incident from Phase 4, the builder
  returns non-empty metrics/logs/traces for the scoped pods.
- **5.2** Evidence summary extraction: compute the structured features
  (`oom_killed_count`, `cpu_throttled_pct`, `p99_latency_delta`,
  `error_rate_delta`, `recent_deploy_diff`,
  `dependency_error_correlation`) from the raw query results, each
  with `evidence_refs` pointing at source rows/queries.
  *Acceptance*: unit tests with fixture Prometheus/Loki/Tempo
  responses produce the expected evidence summary values and correct
  `evidence_refs`.
- **5.3** Incremental re-enrichment: scheduled re-query at
  T+30s/60s/120s, updating the evidence summary in the `incidents`
  row.
  *Acceptance*: an integration test observes at least 2 enrichment
  ticks updating `evidence_summary` for a live incident.
- **5.4** Immutable Evidence Snapshot: on demand (called by the
  Evaluation Harness in Phase 8), freeze the full evidence set to
  `datasets/snapshots/EVT-<incident_id>-v1/` with a content hash,
  and record `evidence_snapshot_id`/`snapshot_hash` on the `incidents`
  row.
  *Acceptance*: snapshot files exist on disk; re-computing the hash of
  the frozen files matches the recorded `snapshot_hash`.

### Phase 6 — Deterministic RCA rules
*Depends on: 5.2.*

- **6.1** `memory_exhaustion` rule signature: scoring function over
  `evidence_summary` (per the Correlation Engine section).
  *Acceptance*: unit tests with fixture evidence summaries covering a
  clear-positive case, a clear-negative case, and a borderline case,
  asserting expected `hypothesis_score` ranges.
- **6.2** `cpu_throttling` rule signature, same testing approach.
- **6.3** Correlation Engine orchestration: run all registered rules
  against an evidence summary, return the ranked
  `[{category, hypothesis_score, supporting_evidence_refs}]` list;
  re-runs automatically on each Context Builder enrichment tick (5.3).
  *Acceptance*: integration test shows the ranked list updates between
  two enrichment ticks when the underlying evidence summary changes.

### Phase 7 — One Chaos experiment
*Depends on: 1.3, 3.x, 4.x, 5.x, 6.1.*

- **7.1** Install Chaos Mesh into the kind cluster
  (`faults/chaos-mesh/`).
  *Acceptance*: Chaos Mesh dashboard/CRDs are reachable; a trivial
  smoke-test experiment applies and cleans up successfully.
- **7.2a** *Spike, timeboxed*: validate experimentally whether Chaos
  Mesh `StressChaos` reliably drives the demo app's process (not some
  other process in the container) to be the OOM victim, under the
  resource limits set in 1.3. Chaos Mesh's stress injector adds its
  own memory-consuming process into the container and exposes OOM-
  adjustment controls, but there's no guarantee in advance that it
  — rather than the application process — is what gets killed.
  *Acceptance*: a documented finding — either StressChaos reliably
  produces `OOMKilled` on the application container (proceed with
  7.2b as planned), or it doesn't (fall back to a tiny in-process
  fault endpoint/script in the demo app that deliberately allocates
  memory until the container exceeds its limit, and use that as the
  ground-truth memory-exhaustion injector instead). Reproducible
  ground truth matters more than routing every fault through one
  mechanism.
- **7.2b** Define the parameterized memory-exhaustion experiment
  template (StressChaos or the in-process fallback, per 7.2a's
  finding) targeting the demo app service from 1.3.
  *Acceptance*: applying the experiment causes the target pod to hit
  its memory limit and get OOMKilled at least once, observable via
  `kubectl describe pod`.
- **7.3** End-to-end manual run: apply the experiment, confirm an
  `incidents` row is created, evidence summary reflects the OOM event,
  and the Correlation Engine's top hypothesis is `memory_exhaustion`.
  *Acceptance*: documented manual run (screenshot/log excerpt) showing
  the full chain from injection to correct top hypothesis.

### Phase 8 — Evaluation Harness (live mode, RCA accuracy only)
*Depends on: 7.x.*

- **8.1** Experiment Definition schema + trial provenance recording
  (per the Metrics/Provenance sections), scoped down for this phase to
  just: fault definition, evidence snapshot id, correlation result,
  ground truth, RCA accuracy.
  *Acceptance*: running one trial produces a JSON record with all of
  the above fields populated.
- **8.2** Live experiment mode orchestration: baseline health check →
  inject (7.2b's experiment) → wait for incident + correlation → freeze
  evidence snapshot (5.4) → score against ground truth
  (`memory_exhaustion`) → write trial record.
  *Acceptance*: running `apps/evaluation` end-to-end against the kind
  cluster produces a `PASS` trial record when the top hypothesis
  matches ground truth.
- **8.3** Freeze the abstention threshold `θ` (tuned during
  development, before this step) and assert the negative-control
  (no-fault) run's top `hypothesis_score` falls below it, producing
  `NO_DIAGNOSIS` rather than a confident `memory_exhaustion` call.
  *Acceptance*: trial record shows `NO_DIAGNOSIS` on the no-fault run,
  using the pre-frozen `θ`, not a threshold picked after seeing this
  result.
- **8.4** Run 10+ trials (varied timing, repeated) and report RCA
  accuracy for `memory_exhaustion` with a **Wilson interval**.
  *Acceptance*: a generated report (`apps/evaluation/reports/`) states
  N trials, pass rate, and Wilson interval — this is the deliverable
  that proves the milestone.

---

**Milestone exit criterion**: Phase 8.4's report shows the zero-AI
pipeline (Watcher → Detector → Context Builder → Correlation Engine →
Evaluation Harness) correctly identifies injected memory-exhaustion
faults with a defensible accuracy number, and correctly abstains
(low score, no false positive) on no-fault trials. Only once this
holds does Phase 9 (LLM Reasoning) begin — at that point the LLM is a
measurable experimental treatment layered on a proven foundation, not
the foundation itself.
