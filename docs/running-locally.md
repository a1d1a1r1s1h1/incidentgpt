# Running IncidentGPT locally

Everything runs in a local `kind` cluster. Nothing here touches a cloud
account and no API keys are required — the LLM reasoning stage is not
wired into the live pipeline yet, so what runs today is the
deterministic path: watch → detect → build context → correlate.

## What you can look at right now

If the cluster is already up, these are the interfaces that exist.
There is **no IncidentGPT UI yet** — the frontend belongs to Phase 12's
human-approval gate and has not been built. `frontend/` is empty on
purpose.

```bash
kubectl -n monitoring port-forward svc/kps-grafana 3000:80
```
Grafana at <http://localhost:3000>, login `admin` / `admin` (chart
default, dev-only). Metrics, logs and traces for the demo app.

```bash
kubectl -n chaos-mesh port-forward svc/chaos-dashboard 2333:2333
```
Chaos Mesh at <http://localhost:2333> — the fault-injection experiments
and their status.

```bash
kubectl -n incidentgpt port-forward svc/incidentgpt-core 8000:8000
```
IncidentGPT Core's OpenAPI docs at <http://localhost:8000/docs>.

Incidents themselves are rows in Postgres. Until the UI exists, read
them with the query at the end of this document.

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
DATABASE_URL="postgresql://incidentgpt:incidentgpt-dev-password@localhost:5432/incidentgpt" \
  python infra/postgres/migrate.py
```

The password is a committed dev-only default; this cluster is local and
disposable.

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
  --database-url "postgresql://incidentgpt:incidentgpt-dev-password@localhost:5432/incidentgpt" \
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

## Tearing down

```bash
kind delete cluster --name incidentgpt
```
