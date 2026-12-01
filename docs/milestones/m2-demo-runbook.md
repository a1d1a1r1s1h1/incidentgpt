# M2 gate demonstration: the first end-to-end pipeline, no AI

For the live demonstration that the charter's M2 gate calls for (Trello Task 15, last item). The
evidence it will be shown against is in [m2-gate-record.md](m2-gate-record.md); this page is how to
run it.

> **The gate (charter, Table 15, M2):** an injected memory-exhaustion fault is detected, scoped,
> built into evidence, correlated and scored end to end with no AI component involved.

**Status of this runbook (2026-10-20).** Every command below was checked to exist (the evaluation
CLI's help, `kubectl`, and the Prometheus query were run), and **the live run was rehearsed the same
day: `TRIAL-0104` passed** (91 seconds, one incident, `memory_exhaustion`, rules 1.2, `rules_only`;
details in [the gate record](m2-gate-record.md)). The rehearsal ran with the `loadgen` alert firing, before
that was fixed on 2026-10-21 (step 5 below), and was not affected. That was a rehearsal on the day it was
written, not a rehearsal for the sponsor's date: do another before it (step 6). That second rehearsal was
run on 2026-10-21: **`TRIAL-0105` passed** (89 seconds, one incident, `memory_exhaustion` 0.771, rules 1.2,
`rules_only`), the first trial on the fixed load generator, whose background traffic is about 5% busier than
in the 55 trials before it. A third was run on 2026-10-23, on the Core image rebuilt on 22 October, after a cold
boot of the stack: **`TRIAL-0106` passed** (85 seconds, one incident, `memory_exhaustion` 0.550). What it showed,
and what to say about it, is in "What the rehearsal of 23 October showed" below.

It builds on [the Sprint 2 runbook](../sprints/sprint-2-demo-runbook.md), which shows the first half
of the chain by hand (inject, detect, scope, evidence, freeze). M2 adds the last two steps,
correlation and scoring, which the evaluation harness does.

## The chain

```
evaluation harness: StressChaos memory stressor (100 MB) into `payment` (64 MiB limit)
  -> Watcher sees the event            -> incident opened and fingerprinted
  -> scope computed                    (pod, node, deployment, upstream/downstream)
  -> Context Builder pulls evidence    (metrics, logs, traces, Kubernetes events), snapshot frozen + hashed
  -> rule-based correlation            (ranked hypotheses; abstains below 0.35)
  -> trial scored against the ground truth recorded before the fault
```

No model, retrieval or reasoning step is in this path: `pipeline.configuration` is `rules_only`.

## Schedule: the demo is Thursday 29 October 2026, about 18:30 EDT

The project's M2 gate date is 28 October, a day earlier. If the gate date decides the go/no-go, agree with the
sponsor which date counts; this schedule assumes the 29th and uses the 28th as the final rehearsal.

**Until demo day** the public tunnel and the shadow worker are off (stopped 2026-10-22), so nothing is
exposed and the GPU is free. Start no game next to the stack. **Do not shut down or restart the laptop from
two hours before the demo until it is over**: all 8 restarts between 19 and 22 October were Start-menu
shutdowns (Windows event log: no crashes, no pending update), and each took the cluster, gateway and tunnel
with it.

**The demo is on campus Wi-Fi, and that is untested.** The hosted app reaches this laptop through a Cloudflare
tunnel, which needs outbound connections to Cloudflare (port 7844, per Cloudflare's documentation). Some campus
and guest networks block that, and the tunnel is only known to work from the home network. When the tunnel
starts it prints a "CONNECTIVITY PRE-CHECKS" table (DNS, UDP and TCP to Cloudflare); every line must say PASS.
Sign in to any Wi-Fi portal first. If they do not pass, use a phone hotspot; if that is not possible, demo from
the backend console on the laptop and the recorded trials (see "If something goes wrong").

**What has and has not been tried (2026-10-23).** A cold start of the stack with `scripts\hosted\start-stack.ps1`
(no `-Hosted`) was run for the first time after a Start-menu shutdown and passed: Docker started on its own, no
port workaround was needed, and 3 nodes were `Ready` with all pods `Running` three minutes after the boot. It was
done at home, not on campus Wi-Fi. **Not yet tried: `-Hosted` after a cold boot, and the tunnel on the campus
network.** That is what the dry boot below is for.

| When | What |
|---|---|
| **Mon 26 or Tue 27 Oct: a dry boot, at the demo location** | Shut the laptop down as usual, then on campus Wi-Fi run `scripts\hosted\start-stack.ps1 -Hosted` ([hosted-frontend.md](../hosted-frontend.md), "After a reboot"): the first test of `-Hosted` and of the tunnel on that network (the cold start without `-Hosted` passed on 23 Oct). Check the pre-checks pass, set the address in Lovable, publish, and confirm the hosted app connects. Then shut down again. No fault is injected. |
| **Wed 28 Oct, evening** (final rehearsal, at the demo location on the demo network) | The whole "Before the demo" list below, then the live run once. It is recorded like any trial (no trial is deleted): add it to the gate record the way `TRIAL-0105` was, run `scripts/trials_by_version.py` and check the `excluded` flag. Then wait 12 minutes and leave the laptop idle. The shadow worker stays off. |
| **Thu 29 Oct, 16:30** (two hours before) | Plug in. Close games and anything GPU-heavy. Run `scripts\hosted\start-stack.ps1` (no `-Hosted` yet, so nothing is public): it starts Docker, waits for 3 `Ready` nodes and all pods `Running`, and applies the port workaround if kubectl says "connection refused" ([hosted-frontend.md](../hosted-frontend.md), "After a reboot"). |
| **17:30** (one hour before) | `scripts\hosted\start-stack.ps1 -Hosted` (it starts only what is missing and prints the tunnel address; check the connectivity pre-checks say PASS). Set the address as `INCIDENTGPT_API_URL` in Lovable, publish, and open the hosted app signed in as the operator. The graph must load; the RAG and LLM cards show "shadow" only for incidents the worker processed (the rehearsal incidents), which is fine. |
| **18:00** | The "Before the demo" list: no chaos left over, `loadgen` alert not firing, the newest incident at least 12 minutes old. |
| **18:15** | `ollama ps` lists nothing. No builds, no tests, no other heavy program. **Leave the shadow worker off** for the live run. From here the laptop is idle. |
| **18:30** | The live run (below). The injection needs the project owner's explicit go at that moment. |
| **After** | Optionally `scripts\hosted\run-shadow.ps1`; it lights the live incident in a few minutes (4 on a free GPU). Record the date, who attended and the decision on Trello Task 15. Close the tunnel window. |

## What the rehearsal of 23 October showed (`TRIAL-0106`, 14:39 EDT)

It passed, on the cluster after a cold boot at 13:22: one incident on `payment` about 8 seconds after the
injection, `memory_exhaustion`, rules 1.2, `rules_only`, 85 seconds ([the gate record](m2-gate-record.md) has the
detail). Expect the same on screen, and be ready for these, which were seen and are not faults in the demo:

- **The score is 0.55, not 0.77.** `TRIAL-0104` and `0106` scored 0.550 (`oom_killed` and `restart_spike`);
  `0105` scored 0.771 because a third signal, `memory_pressure`, happened to fire. It varies with scrape timing
  and both are well above the 0.35 abstention threshold. Do not promise a number.
- **A second incident can appear on `checkout`, about 40 seconds later, also `memory_exhaustion`, at a higher
  score (0.783 in the rehearsal).** `checkout` calls `payment`, so its evidence includes `payment`'s OOM kill and
  the rules name the same root cause for the upstream service. Say that; the faulty pod is `payment`, and the
  incident to show is the one whose workload is `payment`. It did not appear in the earlier two rehearsals.
- **`PrometheusMissingRuleEvaluations` fires on this laptop** (one skipped round of rule evaluations every
  6 minutes, cause not found). Scrapes were intact in the 14 minutes checked (no target went more than 33 seconds
  without a sample), and the memory fault is detected from the Kubernetes OOM event, not a rule, so it does not
  stop the demo. If asked: it is a known alert on this host, not a pipeline failure.
- **Fault-free `checkout` latency incidents open now and then** (13:50, 13:57, 14:27 EDT), scored 0.23 to 0.26 and
  abstained. The wait for "the newest incident at least 12 minutes old" can therefore take a few minutes; the
  harness itself waits for a quiet window on `payment` only.
- **After a cold boot, wait.** The first stall came at 13:36, 14 minutes after the 13:22 boot (Windows Defender and
  Windows Update were busy at the time; that is a coincidence seen, not a cause shown). Do not run a trial in the
  first 15 minutes after a boot.
- **Keep games closed next to the stack.** With Delta Force running (4.4 cores, 85% of the GPU, 4.8 of its 8 GB)
  the model server has little GPU memory left and the Docker VM competes for CPU. Be careful not to read more into
  it than that: Prometheus's skipped rounds also continued with the game closed, so they are not evidence of the
  game's effect.

## Before the demo (20 min ahead)

1. Docker Desktop running; `kubectl get nodes` shows 3 nodes `Ready`; `kubectl get pods -A` all
   `Running`, including `loadgen`, `watcher`, `incidentgpt-core` and the three `chaos-daemon` pods.
2. **Two port-forwards, verified** (a stale forward after a Core restart has aborted a run twice):

   ```bash
   kubectl -n incidentgpt port-forward svc/postgres 5432:5432 &
   kubectl -n incidentgpt port-forward svc/incidentgpt-core 8000:8000 &
   curl -sf http://localhost:8000/health && echo core ok
   ```

3. No experiment left over from an earlier run (a leftover one means the next injection does
   nothing): `kubectl -n demo get stresschaos,networkchaos,podchaos` must say "No resources found".
4. **Wait at least 12 minutes after any earlier fault or trial.** The evidence window looks back 10
   minutes, and a fault still inside it contaminates the baseline; incidents from the same 60-second
   bucket also merge. The newest incident time:

   ```bash
   kubectl -n incidentgpt exec deploy/postgres -- psql -U incidentgpt -At -c "select to_char(detected_at at time zone 'utc','YYYY-MM-DD HH24:MI:SS'), status, scope->>'deployment' from incidents order by detected_at desc limit 5;"
   ```

5. **Check the `loadgen` baseline.** On 2026-10-20 the load generator crept to about 60 MiB of its
   64 MiB limit, so the alert `DemoContainerMemoryNearLimit` fired for it and the pipeline kept
   opening `memory_exhaustion` incidents on `loadgen` (fingerprint `demo:loadgen-...`) with no fault
   injected. **Fixed on 2026-10-21 00:33:50 UTC**: it built a new TLS context on every request and the
   discarded ones piled up; it now builds one
   ([evaluation-validity.md](../experiments/evaluation-validity.md), section 7). Right after the fix it
   held at about 18 MiB. So before the demo, check that the alert is **not** firing, and that the
   working set is still flat (it was only confirmed for minutes when this was written, not a day):

   ```bash
   kubectl get --raw "/api/v1/namespaces/monitoring/services/kps-kube-prometheus-stack-prometheus:9090/proxy/api/v1/query?query=ALERTS%7Balertstate%3D%22firing%22%7D"
   ```

   If `DemoContainerMemoryNearLimit` is firing for `loadgen` again, the problem is back; say so rather
   than explaining it away. Incidents on `loadgen` from before the fix stay in the console's list:
   ignore them. **The demo incident is the one whose workload is `payment`.** None of the 56 recorded
   trial files mention `loadgen` (`TRIAL-0104` ran with the alert firing, before the fix; the newest,
   `TRIAL-0105`, ran after it), and the harness cannot confuse them: it selects incidents by the target's fingerprint
   (`demo:payment-%` or `demo:payment:%`) and waits for a quiet window on `payment` itself (`runner.py`,
   `wait_for_quiet_window` and `_incidents_since`).

   Also seen firing on 2026-10-20: `AlertmanagerClusterCrashlooping` (cause not investigated).
6. **Rehearse once, then wait 12 minutes, then do the live run.** Record the rehearsal (screen
   capture): it is the fallback. A rehearsal trial is recorded like any other (see below).
7. Laptop plugged in and awake; a suspend during a run invalidates it.
8. **Keep the laptop otherwise idle, from 12 minutes before the run until it is over.** No `docker
   build` or `kind load`, no Core rollout, no model server (`ollama ps` must list nothing), no test or
   frontend build. On 2026-10-21 eleven fault-free `checkout` `latency_degradation` incidents opened
   (13:47 to 19:38 UTC), and the clusters of them line up with the laptop being busy or waking: a Core
   image build and rollout (18:35 to 18:48 UTC) and one local-model run (19:34 and 19:38 UTC). Nine
   abstained; the two during the model run were scored `candidate`, `network_latency`, 0.71 and 0.66,
   with no fault injected. That is consistent with CPU contention on the host; it is not proven. These
   do not touch the harness (it selects `payment` incidents) but they appear in the console list, so the
   demo incident is the one whose workload is `payment`, and they are not to be explained away if asked.

## The live run

From the repository root, with the venv. The database URL is the one in "Running trials" of
[running-locally.md](../running-locally.md).

```bash
.venv/Scripts/python -m evaluation.cli --database-url "<from running-locally.md>" --core-url "http://localhost:8000" run memory-exhaustion-100MB --repeat 1
```

The recorded run `TRIAL-0052` of this experiment took 85 seconds. The harness injects the fault,
waits for it, waits for the incident and the evidence, correlates, and writes
`apps/evaluation/trials/TRIAL-<n>.json`.

**This run is recorded like any other.** The project's rule is that no trial is deleted and an
exclusion needs a stated methodological reason
([evaluation-validity.md](../experiments/evaluation-validity.md)). If the live run fails, say so and
explain it; that is a finding, not something to rerun until it passes. Rerunning immediately also
breaks step 4 above.

## What to show for each clause of the gate

| Clause | Show | Say |
|---|---|---|
| injected | `kubectl -n demo get pods -w`: `payment` is killed and restarts. The trial file's `fault` block. | "The harness injected this; nothing in IncidentGPT was told." |
| detected | Console home or `/incidents`: a new active incident whose workload is `payment` (ignore `loadgen`). | "The Watcher saw the event and opened one incident; duplicates collapse." |
| scoped | The incident page: pod, node, deployment, and what is upstream. | "Scope comes from the topology and the trace-derived dependency graph." |
| built into evidence | The incident's evidence table ("Derived from" column), and `evidence_snapshot_id` and `snapshot_hash` in the trial file. | "Every value traces to its source, and the snapshot is content-hashed, so a later diagnosis is scored against exactly this evidence." |
| correlated | "Ranked hypotheses" on the incident page; `correlation_result` in the trial file. Top hypothesis `memory_exhaustion`; `correlation_version` 1.2; abstains below 0.35. | "Deterministic rules, scores and the evidence they used." |
| scored | `scoring` in the trial file: `outcome`, `rca_correct`, false positive. | "Scored against the ground truth that was recorded before the fault." |
| no AI | `pipeline.configuration` is `rules_only`, and the Diagnosis card says "rules only - no LLM involved". Retrieval and the LLM cards are **unavailable** when the optional shadow worker has not run, and dashed and labelled **"shadow - not the diagnosis"** when it has (see "Shadow reasoning" below). | "The diagnosis path has no model in it. A model is run beside it, in a separate worker, and never writes the diagnosis, the status or the plan." |

## Shadow reasoning (deployed 2026-10-22; optional, beside the pipeline)

Retrieval and an LLM can run beside the pipeline
([ADR-007](../adr/007-shadow-reasoning-as-a-separate-worker.md)). On 2026-10-22 Core was rebuilt with the
API field and the worker was started for the first time, so on the hosted graph the **RAG Retrieval** and
**LLM Reasoning** cards show the model's run for the incidents the worker has processed.

- **What to say about it, where the code is, and what the numbers show:**
  [m2-demo-ai-layer-talking-points.md](m2-demo-ai-layer-talking-points.md).
- **It does not change the gate.** The worker only appends a `reasoning_shadow` event. The diagnosis, the
  status and the plan are the rules'; `pipeline.configuration` is still `rules_only`, and the trial files
  do not contain it.
- **It is heavy.** A model call took 100 to 155 s on a free GPU; one incident took 1,599 s (27 min) while a
  game shared the GPU. **Close games and other GPU programs before the demo.**
- **Stop the worker before the live run and start it again after.** Its window runs `shadow-worker`;
  Ctrl-C stops it. A model run during an injection could open spurious `checkout` incidents (step 8).
  Afterwards it picks up the new incident by itself (about 4 minutes if the GPU is free).
- **The first real result** (the TRIAL-0105 incident): the model named `memory_exhaustion` at 0.8, agreeing
  with the rules. Its grounding check **failed** because the small model left out two required fields; its
  citations were real. Say that if asked, rather than calling it a clean pass.
- **What the LLM is worth so far:** on 47 replayed trials with the same model, rules only 83.0%, rules plus
  LLM 72.3%, LLM only 17.0%. It is shown for comparison, not as a better diagnosis.

## AI-diagnosis mode ([ADR-010](../adr/010-ai-makes-the-diagnosis.md)): rehearsal and the kill switch

In this mode the AI's decision is the diagnosis and the rules are its input and its labelled fallback. It is
**off by default** and nothing above changes unless you switch it on. If you do, the "no AI" row of the table
above no longer applies: `pipeline.configuration` is `full`, the Diagnosis card says **AI diagnosis** with the
model, and the RAG and LLM cards feed it (their wire lights). The M2 gate evidence is the earlier `rules_only`
runs and is not affected. Say so plainly: this is the AI diagnosing, comparable to the rules on the development
trials, and not a held-out accuracy.

**Switch on** (both halves must agree, or the worker refuses to start):

```bash
kubectl -n incidentgpt set env deploy/incidentgpt-core INCIDENTGPT_DIAGNOSIS_MODE=ai
kubectl -n incidentgpt rollout status deploy/incidentgpt-core
```

then, in its own window, `scripts\hosted\shadow-worker.ps1 -Mode ai` (with `INCIDENTGPT_LLM_PROVIDER=lovable` and
the proxy token set, as for the shadow worker). Check first: `scripts\hosted\check-reasoning-proxy.ps1` passes.

**What to expect on one injected fault:** the incident opens with the Diagnosis card **pending** ("gathering
evidence", then "the AI is reasoning"); about two minutes after detection the evidence has converged and the AI
answers in a few seconds; the card becomes **AI diagnosis**, the plan appears from the AI's category, and the
approve and verify steps work as ever. If the AI does not answer within 120 s of convergence, Core settles the
incident to the rules and the card says **rules (AI unavailable)**: that is the safety net working, not a fault.
An AI abstention stays **AI abstained**, with no plan.

**Kill switch (any time, including mid-demo):**

```bash
kubectl -n incidentgpt set env deploy/incidentgpt-core INCIDENTGPT_DIAGNOSIS_MODE=rules
```

and close the worker window. Incidents the AI already diagnosed keep their label; every other incident shows the
rules' diagnosis exactly as before. (`kubectl apply -f apps/core/incidentgpt/k8s/` also resets Core to rules,
because the manifest does not set the variable.)

## Incident memory ([ADR-011](../adr/011-incident-memory.md)): the "Seen before" line

Once an incident is scoped, `GET /api/v1/incidents/{id}` carries `seen_before`, and the hosted app's incident
page shows it as a "Seen before" panel: how often a problem like it was seen before, what was tried and how it
turned out, for example "7 times - last fix restart_pod - worked 7 of 7 - about 3 min". Core's own server-rendered
console does not show it (only the API and the hosted app do). It needs no AI, so it appears before any model has
answered and in rules mode too. It is always on; there is no switch.

**It will often say "No similar past incident", and that is true.** A case is written when an operator approves,
rejects or verifies a plan through the console. The 54 recorded trials were never worked that way, and most of the
incidents in the database aged out untouched, so the library starts nearly empty. The Wednesday rehearsal is what
fills it with real history: inject, **approve and verify** (each incident approved and verified becomes a case), and a
second injection of the same fault then shows "Seen before". To record that the cause was the injected one, run
`python scripts/cases.py confirm CASE_ID memory_exhaustion --ground-truth --actor NAME`. Before the demo run
`python scripts/backfill_cases.py` and check it ends "0 concluding event(s) still have none".

Say plainly what it is: a record of what happened before, not proof that this incident is the same. A past fix that
worked does not confirm that its diagnosis was right (a restart clears many unrelated conditions), which is why a
case says how its diagnosis was confirmed. The AI is shown the same history inside a section that calls it history,
and a case it names but was not shown is treated like a citation that does not exist.

## If something goes wrong

- **No incident after about 60 s:** `kubectl -n incidentgpt get pods`, then `curl localhost:8000/health`.
  If a port-forward dropped, restart it. Otherwise show the rehearsal recording.
- **Fallback evidence that is already recorded:** `TRIAL-0052` (experiment `memory-exhaustion-100MB`,
  correlation 1.2, outcome `PASS`, incident `7ac834d1-3f15-408f-a791-8ce9fc17ad81`), which the gate record
  walks through clause by clause, and the rehearsals `TRIAL-0104` (same experiment and version, `PASS`,
  incident `ddaa2e9a-e0ec-4894-b605-005b4e8102ab`, 2026-10-20) and `TRIAL-0105` (`PASS`, incident
  `6d5e883c-2b1c-4284-81e2-6a861790affe`, 2026-10-21, the first on the fixed load generator).
- **Clean up after every run:** `kubectl -n demo get stresschaos` must be empty again.

## Questions to be ready for

Be straight about these; the gate record has the numbers.

- **"What is the accuracy?"** Development-set results: the rules changed 1.0, 1.1, 1.2 after failures
  were examined. Memory exhaustion passed 21 of 22 recorded trials. This is not held-out accuracy, and
  the held-out evaluation comes after the threshold is frozen (Trello Task 19).
- **"Did it always work?"** No. Version 1.1 failed one of three memory-exhaustion trials; the
  unknown-fault (DNS) trial failed under both versioned rule sets, because the rules name a known
  category rather than abstaining. (Two early negative controls also scored FAIL, but they ran on a
  contaminated baseline and are excluded; the valid controls, 7 in all, had no false positive. That is
  too few to say the false-positive rate is low.)
- **"Why no AI?"** Charter ADR-004: deterministic correlation first, so the baseline is a known quantity
  before any model is added.
- **"Is an LLM involved, then?"** Beside the pipeline, not in it: an optional worker runs a small local model
  on converged incidents and records what it said, labelled shadow. It never writes the diagnosis, the status
  or the plan, it is off the gate's path, and on the evidence so far it is not better than the rules (see
  "Shadow reasoning").
- **"What are those `loadgen` incidents?"** Until 2026-10-21 the load generator crept up to its memory
  limit (it built a TLS context on every request and the discarded ones piled up), so the near-limit
  alert fired on it. They were real signals about a standing condition, not injected faults. It is
  fixed, and the fix is recorded as a dated change to the experiment apparatus.
- **"What are the `checkout` latency incidents nobody injected?"** Real latency signals on a laptop-hosted
  cluster: eleven on 2026-10-21, nine of which the pipeline declined to name. Two, opened while a local
  model was using the CPU, were scored `network_latency` (0.71 and 0.66) with no network fault present, so
  in the field the rules did name a wrong cause twice. The likely cause is host load or sleep/wake, not
  yet shown by a controlled test. This is also why the false-positive rate from 7 negative controls is not
  a field rate.

## What the sponsor decides

Acceptance is the Project Sponsor's, not the repository's (charter, section 2.2).

- [ ] Saw each clause of the gate on a live run (or accepted the recorded run `TRIAL-0052`).
- [ ] Accepts [the gate record](m2-gate-record.md), including that its numbers are development-set results.
- [ ] Decides whether the go/no-go consequence applies. On the recorded evidence it does not.

After the demo, record the date, who attended and the decision on Trello Task 15.
