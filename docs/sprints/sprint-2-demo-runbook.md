# Sprint 2 progress demo: the one live feature

**Feature:** *A fault happens, and the system notices it by itself and freezes the evidence.*

This is the Sprint 2 scope (Trello Tasks 6–12) shown as a single chain. It has no AI in it, which matches the charter's "AI-last" build order.

```
StressChaos injects memory pressure into `payment`
  -> payment is OOM-killed by the kernel
  -> Watcher sees the pod/event change      (Task 7)
  -> POST /internal/incidents/trigger       (Task 9: opened + fingerprinted + deduplicated)
  -> scope computed from topology + traces  (Task 10: payment, and checkout upstream of it)
  -> Context Builder pulls metrics, logs, traces, k8s events  (Task 12)
  -> POST /internal/incidents/{id}/snapshot (Task 12: frozen, SHA-256 content hash)
```

Task 6 is what makes the chain observable (Prometheus, Loki, Tempo, Grafana, alert rules). Task 8 is what the evaluation later scores against.

Rehearsed on the real cluster on 15 Oct 2026: payment was OOM-killed within ~6 s of injection, the incident was open at +17 s, four evidence builds followed (+1 s, +33 s, +62 s, +2 min), and the snapshot froze with a SHA-256 hash. (An earlier run, in `faults/chaos-mesh/README.md`, saw the container killed ~28 s after injection and the incident open 1 s after that. Timing varies, so say "within seconds", not "in one second".)

---

## Before the demo (15 min ahead)

1. Start **Docker Desktop**. Wait until the kind node containers are running.
2. `kubectl get nodes` shows 3 nodes `Ready`.
3. `kubectl get pods -A` shows everything `Running`, including `loadgen` and `chaos-daemon` on every node.
4. `./scripts/host.sh` opens the three port-forwards: console `localhost:8000`, Grafana `localhost:3000` (`admin`/`admin`), Chaos Mesh `localhost:2333`.
   **Sign in to the console before you present** (the login screen is now the first thing anyone sees): the operator credential is in `apps/core/incidentgpt/k8s/deployment.yaml` (see "Signing in" in `docs/running-locally.md`). Sessions last 8 hours, so signing in once beforehand is enough. `curl` calls to `/internal/*` and `/health` need no login.
5. Keep the laptop awake and plugged in. A suspend during a run invalidates it.
6. **Do one rehearsal run now, then wait at least 12 minutes before the live one.** The evidence window looks back 10 minutes, and a fault from the rehearsal still inside it contaminates the baseline (see `docs/experiments/evaluation-validity.md`). Incident dedup is by 60-second fingerprint bucket, so back-to-back runs can also merge into one incident.
7. **Record the rehearsal** (screen capture). It is your fallback if the live run misbehaves.
8. **Clean up after every run:** `kubectl -n demo delete stresschaos payment-memory-exhaustion`. Re-applying an experiment that still exists does **not** inject again, and the live demo would silently do nothing. Check with `kubectl -n demo get stresschaos` (it should say "No resources found").
9. A rehearsal incident stays on the console as "active" for a while. If one is still showing when you start, that's fine: say so, or use it for the evidence walkthrough and skip the injection.

## Live script (about 5 minutes)

| Step | Show | Say |
|---|---|---|
| 1. Healthy | Console home `/`: all services green. Grafana: the payment dashboard. | "This is the instrumented environment from milestone M1: metrics, logs and traces for every service." |
| 2. Inject | `kubectl apply -f faults/chaos-mesh/memory-exhaustion.yaml` (or the Chaos Mesh UI at :2333) | "I'm pushing 100 MB of memory pressure into a service with a 64 MB limit. Nothing in IncidentGPT knows I did this." |
| 3. Watch | `kubectl -n demo get pods -w`: `payment` goes `OOMKilled`, restarts. | "The kernel killed it. That's the ground truth we score against later." |
| 4. Detect | Console home: a new active incident appears (refresh if needed). | "The Watcher saw the event and opened an incident within seconds. Duplicate signals collapse into one." |
| 5. Scope | Open the incident. Show the affected workload and its upstream. | "Scope comes from the infrastructure graph and the trace-derived dependency graph, so checkout is flagged as downstream of the failure." |
| 6. Evidence | On the incident page, scroll past "Ranked hypotheses" to **Evidence summary**: each feature has a "Derived from" column (`prometheus:…`, `tempo:<trace id>`, `k8s_resource_event:<id>`). | "Metrics, traces and Kubernetes events, every value traceable to its source." (The page has no event timeline. To show one, use the `incident_events` query in the section below.) |
| 7. Freeze | Wait until ~2 min after the incident opened (the evidence window), then `curl -X POST localhost:8000/internal/incidents/<id>/snapshot`. Talk through Grafana while you wait. | "This freezes the evidence and returns a content hash. Any later diagnosis, human or machine, is scored against exactly this evidence." |

Finish on the returned `snapshot_hash` and the `evidence_snapshot_frozen` event on the incident.

## Commands you will need

```bash
# latest incident id (for the snapshot call)
kubectl -n incidentgpt exec deploy/postgres -- psql -U incidentgpt -At -c "select incident_id from incidents order by detected_at desc limit 1;"

# the incident's event timeline (detected -> context_built -> ... -> evidence_snapshot_frozen)
kubectl -n incidentgpt exec deploy/postgres -- psql -U incidentgpt -c "select event_type, occurred_at from incident_events where incident_id='<id>' order by occurred_at;"
```

## If something goes wrong

- **No incident appears after ~60 s:** `kubectl -n incidentgpt get pods` (core and watcher running?), then `curl localhost:8000/health`. If the port-forward dropped, rerun `./scripts/host.sh`. Otherwise switch to the recording.
- **Stale incident from the rehearsal in the way:** use the one that is already there and skip the injection; the evidence chain is identical.

## Questions to be ready for

- **"The console also shows hypotheses and a remediation panel. What is that?"** The honest answer: the pipeline is ahead of the charter schedule. The deterministic correlation, the remediation planner and the human approval gate already exist; they are scheduled for later sprints and will be demonstrated and evaluated then. Decide your answer before the demo rather than improvising it.
- **"Why no AI yet?"** Charter ADR-004: deterministic correlation first, so the baseline is a known quantity before any LLM is added. If the AI layer later does worse or no better, the project can say exactly why.
- **"How do you know the evidence wasn't altered afterwards?"** The snapshot is content-hashed when frozen; the hash is stored on the incident.
- **"Is this one fault type only?"** This run is memory exhaustion. The other four categories are in the taxonomy and runbooks.
