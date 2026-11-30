# Running IncidentGPT locally

Everything runs in a local `kind` cluster. Nothing here touches a cloud
account and no API keys are required — the LLM reasoning and RAG
stages are built and unit-tested but not wired into the live pipeline,
so what runs live today is the deterministic path: watch → detect →
build context → correlate → plan remediation → policy check → (on
approval) execute → verify.

## Signing in

The console (`/`, `/ui`, incident and workspace pages, `/docs`) sits behind
a login, because its Approve button really executes actions against the
cluster. The operator account is `INCIDENTGPT_OPERATOR_USER` /
`INCIDENTGPT_OPERATOR_PASSWORD`, next to `INCIDENTGPT_SESSION_SECRET` (which
signs the session cookie). **None of them is in the repo**: they live in the
Kubernetes Secret `incidentgpt-core-secrets`, which
[`scripts/k8s/create-secrets.ps1`](../scripts/k8s/create-secrets.ps1)
generates per cluster (section 1b below). Run it with `-ShowOperatorPassword`
to see the console login once, or read the Secret.

- Sessions last 8 hours; **Sign out** is in the top bar.
- With any of the three settings missing the login refuses everyone (it
  fails closed) and says so on the sign-in screen.
- `/health` stays open without a login. `/internal/*` (the Watcher, the
  Alertmanager webhook and the evaluation harness call it; none can sign in)
  needs the shared bearer token `INCIDENTGPT_INTERNAL_TOKEN` instead, from
  the same Secrets; with no token configured it answers 503 (fails closed).
  The evaluation harness reads the token from `$env:INCIDENTGPT_INTERNAL_TOKEN`.
  After changing a credential, restart the pods that read it:
  `kubectl -n incidentgpt rollout restart deploy/incidentgpt-core deploy/watcher`.
- This is one shared account over a port-forward, not multi-user
  authentication: no rate limiting beyond a short delay on a failed attempt,
  and the session cookie travels over plain HTTP. The approver's name is still
  typed into the form (the reviewers sign by name), so each approval or
  rejection also records the account that was really signed in
  (`authenticated_as`). Per-person accounts are a finding in
  [`docs/security/security-review.md`](security/security-review.md), not
  something this setup provides.

## What you can look at right now

If the cluster is already up, the fastest way to reach everything is

```bash
./scripts/host.sh
```

which checks Docker and the cluster, waits for `incidentgpt-core`'s
rollout, and opens and supervises three port-forwards at once
(reconnecting automatically if a pod restart drops one):

- **Triage console** — <http://localhost:8000> — the primary
  interface: system health, per-service cards, active incidents with
  their diagnosis and a live remediation recommendation, pods, and
  recently resolved incidents. Click any incident for its evidence
  table, or "Investigate" for the node-graph investigation workspace
  showing the full 18-stage pipeline for that specific incident.
  Incident detail and workspace pages both carry real
  Approve/Reject/Verify forms wherever a remediation plan exists and
  policy allows it — this is a real human-approval gate, not a mockup;
  approving really executes the action against the cluster.
- **Incident history** — <http://localhost:8000/ui> — every recorded
  incident.
- **API reference** — <http://localhost:8000/docs> — OpenAPI docs.
- Grafana at <http://localhost:3000> (`admin`/`admin`, dev-only) —
  metrics, logs and traces for the demo app.
- Chaos Mesh at <http://localhost:2333> — fault-injection experiments
  and their status.

To bring these up individually instead:

```bash
kubectl -n incidentgpt port-forward svc/incidentgpt-core 8000:8000
kubectl -n monitoring port-forward svc/kps-grafana 3000:80
kubectl -n chaos-mesh port-forward svc/chaos-dashboard 2333:2333
```

Incidents are also rows in Postgres, for anything the console doesn't
surface directly — read them with the query at the end of this
document.

## Prerequisites

- Docker Desktop
- `kind`, `kubectl`, `helm`
- Python 3.12

The host must stay awake for the length of a trial (~15 minutes). A
suspend during one invalidates it — see
[evaluation-validity.md](experiments/evaluation-validity.md).

## 1. Cluster

```bash
kind create cluster --config infra/kubernetes/kind-config.yaml
```

Three nodes: one control-plane and two workers, so the topology graph
has more than one node to resolve against.

## 1b. Secrets

No credential is committed. Create them once per cluster, **before** sections
2, 4 and 7 (the Core, Watcher, Postgres and Grafana pods do not start without
their Secrets):

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\k8s\create-secrets.ps1 -ShowOperatorPassword
```

It generates the values and creates `postgres-credentials`,
`incidentgpt-core-secrets` and `watcher-secrets` (namespace `incidentgpt`)
and `alertmanager-internal-token` and `grafana-admin` (namespace
`monitoring`). Nothing is written to disk or printed except the console login
you asked for. Use `-Kubeconfig <file>` for another cluster (e.g. AKS) and
`-DryRun` to validate against the API server without creating anything.

- **Re-running is safe**: an existing Secret is kept. `-Rotate` replaces the
  console password, session secret, API token, internal token and Grafana's
  admin password; restart the pods that read them afterwards.
- **The database password is never changed by the script.** A cluster that
  already has `postgres-credentials` keeps its password (the script reads it
  so Core's `DATABASE_URL` matches). To change it, run
  `ALTER ROLE incidentgpt PASSWORD '...'` inside Postgres, then
  `create-secrets.ps1 -DatabasePassword <the new value>`, then restart.
- A cluster set up before this change still has the old committed values
  (the database password `incidentgpt-dev-password`, the old console and
  token values). Treat them as exposed: run the script, restart Core and the
  Watcher, and change the database password as above.

## 2. Observability stack

```bash
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts
helm repo add grafana https://grafana.github.io/helm-charts
helm repo add chaos-mesh https://charts.chaos-mesh.org
helm repo update
```

```bash
kubectl create namespace monitoring
helm install kps prometheus-community/kube-prometheus-stack --version 90.0.0 \
  -n monitoring -f infra/observability/kube-prometheus-stack-values.yaml
helm install loki grafana/loki --version 7.3.0 \
  -n monitoring -f infra/observability/loki-values.yaml
helm install tempo grafana/tempo --version 1.24.4 \
  -n monitoring -f infra/observability/tempo-values.yaml
helm install alloy grafana/alloy --version 1.12.1 \
  -n monitoring -f infra/observability/alloy-values.yaml
```

Alloy rather than Promtail: Promtail reached end of life in March 2026.

## 3. Chaos Mesh

```bash
kubectl create namespace chaos-mesh
helm install chaos-mesh chaos-mesh/chaos-mesh --version 2.8.4 \
  -n chaos-mesh -f faults/chaos-mesh/values.yaml
```

The values file sets the containerd socket (kind's nodes do not run
Docker) and tolerates the control-plane taint. That toleration matters:
a pod on a node with no `chaos-daemon` cannot be injected into at all,
and both CoreDNS replicas live on the control-plane.

## 4. Postgres

```bash
kubectl apply -f infra/postgres/k8s/postgres.yaml
kubectl -n incidentgpt rollout status deploy/postgres

kubectl -n incidentgpt port-forward svc/postgres 5432:5432 &
DATABASE_URL="$(kubectl -n incidentgpt get secret incidentgpt-core-secrets -o jsonpath='{.data.DATABASE_URL}' | base64 -d | sed 's/@postgres[^/]*\//@localhost:5432\//')" \
  python infra/postgres/migrate.py
```

The database URL (with its password) is in the Secret from section 1b; the
`sed` swaps the in-cluster host for the port-forward.

## 5. Demo application

```bash
for svc in checkout payment inventory; do
  docker build -t incidentgpt-demo/$svc:local infra/demo-app/$svc
  kind load docker-image incidentgpt-demo/$svc:local --name incidentgpt
done
kubectl apply -f infra/demo-app/k8s/
```

`checkout` calls `payment` and `inventory`, so traces produce a real
dependency graph. `loadgen` drives steady traffic — without it, latency
and dependency faults are unobservable, since they exist only in the
shape of requests actually being served.

## 6. Alert rules and scrape config

```bash
kubectl apply -f infra/observability/demo-servicemonitor.yaml
kubectl apply -f infra/observability/webhook-receiver/k8s/prometheus-rule.yaml
kubectl apply -f infra/observability/webhook-receiver/k8s/prometheus-rule-latency-errors.yaml
kubectl apply -f infra/observability/webhook-receiver/k8s/alertmanager-config.yaml
```

Memory exhaustion is reported by the kernel and reaches the Watcher
directly. Latency, dependency and DNS faults leave pods `Ready` with no
restarts, so they are detectable only through these metric-based
alerts.

## 7. Core and Watcher

```bash
docker build -t incidentgpt/core:local -f apps/core/incidentgpt/Dockerfile apps/core/incidentgpt
docker build -t incidentgpt/watcher:local -f apps/watcher/Dockerfile apps/watcher
kind load docker-image incidentgpt/core:local --name incidentgpt
kind load docker-image incidentgpt/watcher:local --name incidentgpt

kubectl apply -f apps/core/incidentgpt/k8s/
kubectl apply -f apps/watcher/k8s/
kubectl -n incidentgpt rollout status deploy/incidentgpt-core
```

After any rebuild, confirm the new code is actually running rather than
trusting that a restart implies it. A corrupted build cache once let
`kind load` push a stale image while the rollout reported success:

```bash
kubectl -n incidentgpt exec deploy/incidentgpt-core -- python -c \
  "from incidentgpt.correlation import engine; print(engine.CORRELATION_VERSION)"
```

## 8. Python environment and tests

```bash
python -m venv .venv
.venv/Scripts/pip install -e apps/core/incidentgpt -e apps/watcher -e apps/evaluation
.venv/Scripts/python -m pytest -q
```

Tests are pure — no cluster required.

### Run the CI checks locally

GitHub Actions (`.github/workflows/ci.yml`) runs three checks on every push and pull request. They are
the same commands, from the repository root, with the pinned tools in `requirements-dev.txt`:

```bash
.venv/Scripts/pip install -r requirements-dev.txt
.venv/Scripts/ruff check .     # lint: pyflakes + pycodestyle errors (rule set in pyproject.toml)
.venv/Scripts/mypy             # types: all three packages (config in pyproject.toml)
.venv/Scripts/python -m pytest -q
```

All three must pass before a branch is merged. The lint rule set is deliberately small (real bugs, not
style); formatting and import order are not enforced yet.

## Running trials

Two port-forwards must be live *and verified* before starting a suite.
A stale forward after a Core restart has aborted a run twice:

```bash
kubectl -n incidentgpt port-forward svc/postgres 5432:5432 &
kubectl -n incidentgpt port-forward svc/incidentgpt-core 8000:8000 &
curl -sf http://localhost:8000/health && echo core ok
```

```bash
.venv/Scripts/python -m evaluation.cli \
  --database-url "$DATABASE_URL" \
  --core-url "http://localhost:8000" \
  run all --target-per-experiment 1
```

`--target-per-experiment N` runs only the shortfall needed to reach N
good trials per experiment at the current pipeline version. **Re-issuing
the same command resumes**, so the machine may sleep and the session may
die; the cost is one trial rather than the whole run. Excluded trials do
not count towards the target.

A trial takes roughly 15 minutes, most of it waiting: every feature is a
delta against the ten minutes before detection, so the previous trial's
fault has to leave that window first.

```bash
.venv/Scripts/python -m evaluation.cli list     # available experiments
.venv/Scripts/python -m evaluation.cli report   # summarise recorded trials
```

The report lands in `apps/evaluation/reports_out/`.

`evaluation tune` needs no cluster: it re-runs every stored trial offline at a range of abstention thresholds
and writes `reports_out/threshold-sweep.md` (the evidence behind
[the threshold freeze](experiments/threshold-freeze.md)).

## Replaying the stored trials against a model

`evaluation replay <configuration>` re-runs every stored trial's frozen evidence through one pipeline
configuration (`rules_only`, `llm_only`, `llm_rag`, `rules_llm`, `full`) with no cluster and no fault injected.
Records land in `apps/evaluation/replay_trials/<configuration>/`; `evaluation compare` puts the rows side by side.

**The snapshots are not in git.** `datasets/snapshots/` is ignored, and the originals live on the cluster's
`incidentgpt-snapshots` volume, which disappears if the kind cluster is recreated. After new trials, copy them
out (PowerShell, from the repo root; copy into a new folder, then move the `EVT-*` folders in):

```powershell
kubectl -n incidentgpt get pods                      # the incidentgpt-core pod name
kubectl cp incidentgpt/<that pod>:/data/snapshots .\snapshots-from-cluster
Copy-Item .\snapshots-from-cluster\* .\datasets\snapshots -Recurse
```

**Ollama until the demo, Claude at the end.** The local model (`qwen2.5:7b-instruct`) is the provider for the
language-model rows now; the Claude run comes last. Each record says which model produced it
(`diagnosis.provider`), and a replay **refuses to reuse a record from another model**, so Claude results need
their own folder:

```bash
.venv/Scripts/python -m evaluation.cli replay full --provider ollama      # now
.venv/Scripts/python -m evaluation.cli replay full --provider claude --replay-dir apps/evaluation/replay_trials_claude   # at the end
```

Resuming keeps finished trials, and tries again any trial that was excluded because a snapshot had not been
copied yet or because the model request failed (a laptop that slept mid-call). A trial that abstained live has no
snapshot and stays excluded.

`scripts/evaluation/replay-ollama.ps1` runs the Ollama rows in turn: it waits for AC power, keeps the laptop
awake, and retries failed trials. About two hours a row (about two minutes a trial), so leave it plugged in and do
not run a trial or the demo at the same time.

## Reading incidents directly

Until the UI exists:

```sql
SELECT detected_at,
       fingerprint,
       scope->>'deployment'                       AS workload,
       correlation_result->>'top_category'        AS diagnosis,
       correlation_result->>'top_score'           AS score,
       correlation_result->>'correlation_version' AS pipeline_version,
       enrichment_ticks
FROM incidents
ORDER BY detected_at DESC
LIMIT 20;
```

`evidence_summary` on the same row holds every extracted feature with
the `evidence_refs` it was derived from, and `correlation_result` holds
the full ranked hypothesis list with each signal's activation — which is
what makes a score explainable rather than just a number.

## Shadow reasoning (optional, off by default)

Runbook retrieval and the LLM can run **beside** the pipeline, never inside it
([ADR-007](adr/007-shadow-reasoning-as-a-separate-worker.md)). Nothing it does changes a diagnosis,
an incident's status or a remediation plan, and Core stays `rules_only`. It is a separate process, so
"off" means it is not running; and it refuses to do anything unless `INCIDENTGPT_REASONING=shadow`
is set (a typo is off; `ai` is the diagnosis mode described below). It is not part of the M2 evidence: do not
turn it on before the 28 Oct gate.

You need the Postgres port-forward from "Running trials" and a model server. For local Ollama (no
key, no spend), install it once and pull the model (about 4.7 GB):

```bash
ollama pull qwen2.5:7b-instruct
```

Try it without writing anything. `--dry-run` reasons about each eligible incident (all four enrichment
ticks done, detected in the last two hours, no result yet) and prints the JSON:

```bash
INCIDENTGPT_REASONING=shadow \
  .venv/Scripts/python -m incidentgpt.reasoning.shadow --dry-run   # with DATABASE_URL set, as in section 4
```

A 7B model on the same laptop as the cluster is heavy: it holds about 9 GB while loaded and a dry run
took 253 seconds for one incident. On 2026-10-21 two fault-free `checkout` incidents opened during one
(scored `candidate`, `network_latency`). Do not run it during a trial or the demo, and check `ollama ps`
is empty before either.

On Windows, `scripts\hosted\run-shadow.ps1` starts the Postgres forward and the worker in windows of their
own, with laptop-friendly settings (one incident per poll, only the last 90 minutes); `scripts\hosted\shadow-worker.ps1 -DryRun`
previews without writing. **Both launchers default to `-Mode ai`** (the AI makes the diagnosis, ADR-010): `-Mode shadow`
is the legacy run beside the pipeline, and its start-up line says "SHADOW MODE: what this worker records is NOT the
diagnosis". An older copy of `run-shadow.ps1` that ignores `-Mode` starts a shadow worker whatever you pass, so launch
from a checkout of `main`, and check the worker's first line says "AI diagnosis ON". Stop a shadow worker window before a trial.

Run from the repository root (it reads `knowledge/runbooks`). Drop `--dry-run` to record results; use
`--once` to process what is eligible now and exit, or no flag to keep polling. Each result is one
`reasoning_shadow` row in `incident_events`; a failure is a `reasoning_shadow_failed` row, and after two
the worker leaves that incident alone. Nothing else is written.

**Runbooks in Postgres (T18, [ADR-003](adr/003-pgvector-for-rag.md)).** By default the worker reads the runbook
files into memory. To rank them in pgvector instead, apply migration `0005_knowledge_chunks.sql`, load the table,
and start the worker with `INCIDENTGPT_KNOWLEDGE_STORE=postgres`:

```bash
DATABASE_URL="postgresql://incidentgpt:...@localhost:5432/incidentgpt" \
  .venv/Scripts/python -m incidentgpt.rag.ingest --dry-run   # what would be written; drop --dry-run to write
```

Run it from the repository root. It is safe to repeat: chunks already stored are skipped. Editing a runbook
without raising its `knowledge_version` is refused (exit 3, nothing written, the changed chunk ids are listed), because
a stored diagnosis cites the version that informed it: raise `knowledge_version` in the runbook's front matter and
ingest again; the old version stays in the table and the new one is searched. The worker's start-up line shows
which store it uses.

| Variable | Default | Meaning |
|---|---|---|
| `INCIDENTGPT_REASONING` | off | `shadow` runs the worker beside the pipeline; `ai` makes its answer the diagnosis ([ADR-010](adr/010-ai-makes-the-diagnosis.md), needs `INCIDENTGPT_DIAGNOSIS_MODE=ai` too, see below); anything else is off |
| `INCIDENTGPT_DIAGNOSIS_MODE` | `rules` | read by **Core and the worker**: `rules` is the diagnosis as it always was; `ai` makes the AI's decision the diagnosis, with the rules as its input and its labelled fallback. Only exactly `ai` counts; a typo is `rules` |
| `INCIDENTGPT_MIN_VERIFICATION_WINDOW_SECONDS` | `180` | read by **Core**: the console refuses to verify a fix until this many seconds after it ran (the read-only API reports when verification opens), because an earlier check cannot show recovery and a recorded verdict cannot be redone. `0` switches the wait off on purpose (a rehearsal); empty, non-numeric or negative falls back to `180`, so a typo cannot disable it |
| `INCIDENTGPT_LLM_PROVIDER` | `ollama` | `ollama`, `claude` (reads `ANTHROPIC_API_KEY` and spends money) or `lovable` (Gemini Flash through the Lovable gateway, [ADR-009](adr/009-gemini-through-the-lovable-gateway.md): needs `INCIDENTGPT_REASONING_PROXY_TOKEN`, sends the evidence to Lovable and Google, spends Lovable AI credits) |
| `INCIDENTGPT_LLM_MODEL` | `qwen2.5:7b-instruct` (`claude-opus-5` for `claude`, `google/gemini-3.8-flash` for `lovable`) | model name |
| `INCIDENTGPT_OLLAMA_URL` | `http://localhost:11434` | Ollama server |
| `INCIDENTGPT_LOVABLE_URL` | `https://incidentgpt.lovable.app/api/reason` | the Lovable app's reasoning route (only for `lovable`) |
| `INCIDENTGPT_LLM_TIMEOUT_SECONDS` | 900 | how long one model call may take before it counts as a failure (the worker is in the background, so a long wait is fine; with the GPU shared with another program, 300 s was not enough) |
| `INCIDENTGPT_KNOWLEDGE_DIR` | `knowledge/runbooks` | runbook corpus |
| `INCIDENTGPT_KNOWLEDGE_STORE` | `memory` | where the runbooks are searched: `memory` reads the files above; `postgres` searches the `knowledge_chunks` table with pgvector (load it first, see above). Anything else stops the worker at start-up. If the table is empty the worker warns and uses the files |
| `INCIDENTGPT_REASONING_LOOKBACK_MINUTES` | 120 | ignore incidents older than this |
| `INCIDENTGPT_REASONING_BATCH` | 3 | incidents per poll |
| `INCIDENTGPT_REASONING_POLL_SECONDS` | 15 | poll interval |

Exit codes: 0 done (or off), 2 configuration or `DATABASE_URL` missing, 3 Ollama not answering or
the model not pulled (the message says which, and what to run).

To see a result: `GET /api/v1/incidents/{id}` has a `shadow` section (null when there is none;
`diagnosis` stays null), and the investigation page lights **RAG Retrieval** and **LLM Reasoning**
labelled "shadow - not the diagnosis", with the wire from the LLM into Diagnosis left dark.
Core must be rebuilt and rolled out (section 7) for the API and the console to read these events; the
worker itself runs on your machine, not in the cluster.

### AI diagnosis mode (ADR-010)

The same worker can make the diagnosis: with `INCIDENTGPT_REASONING=ai` the AI's decision, not the rules', is
the incident's diagnosis, and the rules are its input and its labelled fallback
([ADR-010](adr/010-ai-makes-the-diagnosis.md)). It is **off by default**, and the M2 gate evidence (`rules_only`)
is not affected. Two places must agree, and the worker refuses to start if they do not:

- **Core** reads `INCIDENTGPT_DIAGNOSIS_MODE` (the console, the API, the plan and the verification follow it).
- **The worker** needs `INCIDENTGPT_REASONING=ai` and `INCIDENTGPT_DIAGNOSIS_MODE=ai` in its own environment;
  `scripts\hosted\shadow-worker.ps1 -Mode ai` sets both.

```bash
kubectl -n incidentgpt set env deploy/incidentgpt-core INCIDENTGPT_DIAGNOSIS_MODE=ai
kubectl -n incidentgpt rollout status deploy/incidentgpt-core
```

Back to rules at any time (the kill switch), then stop the worker window:

```bash
kubectl -n incidentgpt set env deploy/incidentgpt-core INCIDENTGPT_DIAGNOSIS_MODE=rules
```

`kubectl apply -f apps/core/incidentgpt/k8s/` also resets Core to `rules`: the manifest does not set the variable.
An AI diagnosis already written keeps its label whichever mode Core is in.

What an incident shows, and what the label means:

| Label | Meaning | Plan |
|---|---|---|
| gathering evidence / the AI is reasoning | no conclusion yet (until 120 s after the last enrichment tick) | none yet |
| AI diagnosis | the AI's category, grounded against this incident's own evidence | from that category |
| AI proposes | a cause outside the taxonomy; shown, never planned from | none |
| AI abstained | the AI declined to conclude; **not** a fallback | none |
| rules (AI unavailable) | the AI failed twice, or did not answer within 120 s of convergence | from the rules' category |
| rules (AI answer ungrounded) | the AI's answer cited evidence that does not exist, or left out required fields | from the rules' category |
| rules (AI did not run) | an incident from before the AI was switched on | as the rules had it |

The first write of `incidents.diagnosis` wins, so a late answer never changes a diagnosis a person may be looking
at. The stored plan follows the diagnosis only while nobody has approved, rejected or executed anything.

### Incident memory (ADR-011)

Every approval that fails or is verified, and every rejection, becomes a **case** in Postgres, and recurrences are
recalled: the incident page says how many times a problem like it was seen before, what was tried, and how it
turned out ([ADR-011](adr/011-incident-memory.md)). It is **always on: there is no switch**, because a switch
could be used to leave an incident out. Apply the tables once with `python infra/postgres/migrate.py` (the
migration is additive; nothing existing is altered), then roll Core out (section 7).

- A case is written in the same transaction as the outcome. If writing it fails, the outcome still commits, a
  `case_write_failed` event says so, and Core's loop writes the case on a later pass.
- The **as-of** rule: an incident only ever recalls cases that concluded before it was detected, so a replay of an
  old trial sees what the system knew then. An active incident reads a rollup (one key lookup); a concluded one
  reads an indexed aggregate bounded by its detection time.
- Facts are immutable (a database trigger refuses to change them) and a case is never deleted. A person can only
  add judgement, and each act is logged with who did it. A disputed case stays visible and counted, labelled.
  (Someone who owns the database can still alter rows directly; the guards stop the application and casual
  paths, they are not tamper-proofing.)

```bash
python scripts/backfill_cases.py                      # write any missing case; prints how many still have none (expected 0)
python scripts/cases.py confirm CASE_ID memory_exhaustion --ground-truth --actor NAME
python scripts/cases.py review CASE_ID --actor NAME   # mark reviewed (a lesson reaches the AI only once reviewed)
python scripts/cases.py lesson CASE_ID "TEXT" --actor NAME
python scripts/cases.py dispute CASE_ID "REASON" --actor NAME
python scripts/export_cases.py --out knowledge/incidents   # a generated, read-only copy as Markdown
```

All need `DATABASE_URL` (the Postgres forward). The exported files are regenerated from the database, marked "do
not edit", and never read back. Evaluation records state whether the memory was in play (`pipeline.case_library`),
and the offline replay has a `full_no_memory` configuration as the baseline for measuring what the memory adds.

## Tearing down

```bash
kind delete cluster --name incidentgpt
```
