# Threats to validity in the live evaluation, and what guards them

This records the ways a trial in this harness can produce a number that
looks like a result and is not one. Every entry below was found by
running the experiment and reading what came out, not by reasoning
about the design beforehand — which is itself the finding worth
stating: none of these were visible from the code.

They share a structure. In each case the harness produced a well-formed
trial record, the number inside it was wrong, and the error pointed at
the system under test rather than at the apparatus. That direction is
not a coincidence. A pipeline that is never given a fault to find, or
is given one it cannot see, looks exactly like a pipeline that failed
to find it.

## 1. Contaminated evidence windows

Every headline feature is a delta against the ten minutes before
detection. A trial started while a previous fault is still inside that
window measures the previous fault as its own baseline.

This does not weaken the measurement, it inverts it. Two latency trials
measured p99 baselines of 2465ms and 1404ms against a ~1020ms incident
p99, so 500ms of actively injected delay produced a *negative* latency
delta — the fault registered as an improvement.

Waiting a fixed wall-clock gap is not sufficient, because it assumes
when the previous disturbance ended. Two distinct checks are needed,
and both were learned the hard way:

- The previous trial's fault must have left the lookback. Waiting for
  the previous *incident* to age out is not the same thing:
  `detected_at` is when the alert fired, while the injection kept
  running for minutes afterwards.
- No fault evidence and no incident may remain in the window for the
  observed service. Counting only Kubernetes fault rows is not enough:
  latency and dependency faults leave pods `Ready` with no restarts, so
  a row-based check reports a clean window while the telemetry is still
  full of the previous disturbance.

Trial throughput is bounded by the lookback window as a result, not by
fault duration.

## 2. The apparatus appearing in its own measurements

Prometheus scrapes were being traced. A `GET /metrics` span is a root
span with no downstream call, so it scores a downstream-latency share
of exactly zero. At a ten-second scrape interval those were 6 of every
20 root spans, and they pulled the mean from ~0.85 to 0.596 during an
actively injected delay — the difference between the discriminating
signal firing and not firing.

A scrape interval was silently deciding whether the correct diagnosis
was reachable. Tracing now excludes `/metrics` and `/health`, matching
the exclusion the alert rules already made.

The general form: any observability the evaluation adds is a candidate
for appearing in the data the evaluation reads.

## 3. Faults that never happened

Creating a Chaos Mesh custom object only means the API server accepted
it. The DNS experiment reported:

```
Selected: True, AllInjected: False
kube-system/coredns-…  Failed Apply:
  "cannot find daemonIP on node incidentgpt-control-plane"
```

`chaos-daemon` is a DaemonSet with no tolerations, so the
control-plane's `NoSchedule` taint kept it off that node, and a pod on
a node with no daemon cannot be injected into. Both CoreDNS replicas
live there. The fault never existed — and the trial recorded a clean
abstention on an unknown fault, which is exactly the behaviour that
experiment was built to look for.

`Selected: True` is the trap: the pods were found, they simply could
not be reached, so a selector check alone would have reported success.
Trials now wait for `AllInjected` and are excluded when it never
arrives.

## 4. A stalled host

The evaluation host suspended seconds after an injection. Prometheus
recorded no scrapes at all between 17:45:13Z and 18:12:13Z. No alert
could evaluate while the cluster was frozen; the alert fired 0.6
seconds after the trial gave up waiting.

The record was indistinguishable from a genuine detection failure. Left
alone it would have entered the report as evidence that dependency
outages are not detected — the opposite of what happened, since the
fault was never observable at all.

Wall clock catches it. A trial's own timeouts and sleeps bound how long
it can legitimately take, so running far past that budget means time
passed in which the cluster was not running.

## 5. Silence from a stage that never ran

A fault that opened no incident was never put to the correlation
engine. Scoring that as an abstention credits the system with judgement
it did not exercise: it reads as "declined under weak evidence" when
what happened is "never noticed".

Detection and diagnosis are separate pipeline stages with separately
reported metrics, and a detection failure hiding inside a diagnosis
metric defeats that — in the direction that flatters the system.
`NO_DETECTION` is therefore a distinct outcome from `ABSTAINED`.

## 6. Averaging across a rule change

The correlation rules changed materially during Phase 11 — three
categories added, weights rebalanced, a signal's inputs corrected —
while every trial continued to record `correlation_version: 1.0`. The
report pooled them into a single accuracy figure.

An average taken across a rule change describes no system that ever
existed. Provenance exists so a number can be traced back to the rules
that produced it, and a version string that does not move when the
rules do defeats its own purpose. Only trials sharing a version are
pooled now; earlier ones are reported as superseded rather than
dropped, because they are real results about a different system.

## 7. The load generator alarming on itself

The steady traffic that makes latency, dependency and DNS faults observable
(`infra/demo-app/k8s/loadgen.yaml`) is part of the apparatus. It was found
growing in memory: 36 MiB to 61.6 MiB over eight hours (about 7 MiB an hour)
against a 64 MiB limit. The near-limit alert (`DemoContainerMemoryNearLimit`)
therefore fired on the load generator itself for hours, and the pipeline
opened `memory_exhaustion` incidents on `loadgen` with no fault injected
(three on 2026-10-20, 21:29 to 22:17 UTC).

It was not a leak in the strict sense. `httpx.post()` builds a fresh default
TLS context on every call, loading the CA bundle, even for an `http://` URL.
Measured on the image's own httpx version (0.27.2): about 60 KiB of native
memory per call, all of it released by a garbage collection, none of it
released promptly. A request cost 340 ms of CPU on the development machine
and 3.8 ms with a context built once.

**What it did not touch.** The harness selects incidents by the target's
fingerprint and waits for a quiet window on the target service only, so
incidents on `loadgen` never enter a trial. None of the 56 trial files
mention `loadgen`, and `TRIAL-0104` ran with the alert firing and opened
exactly one incident. `TRIAL-0105` (2026-10-21 20:04 UTC) is the first trial
on the fixed loop; it opened exactly one incident and passed. It would have been visible to anyone watching the
console, which is why it is recorded here.

**The change, 2026-10-21 00:33:50 UTC.** One TLS context is built once and
passed to each call (`verify=ctx`). Each call still makes its own client and
its own connection, deliberately: a shared keep-alive client would change how
DNS and partition faults reach the traffic. The URL, the one-second sleep, the
image and the resource limits are unchanged.

**What it changed.** The request rate, measured from `checkout`'s access log,
went from about 0.83 a second (100 requests in 120 s) to about 0.87 (157 in
180 s) -- up roughly 5%, because a request no longer spends time building a
context. Memory after four minutes was 18.5 MiB and flat, with no failed
requests. So this is a small but real change to the background traffic:
trials through `TRIAL-0104` (the last started 2026-10-20 23:56 UTC) ran on the
previous loop, later ones run on this one. Rates are not compared across that
line without saying so.

**Still to confirm:** that the working set stays flat over a day. The earlier
climb took hours to show.

The general form is the one in section 2: a change to the apparatus is a
change to the experiment, so it is dated here even when it looks like
housekeeping.

## 8. The model server changing under a replay row

The language-model rows of the ablation (`llm_only`, `llm_rag`, `rules_llm`, `full`) are replays through a local
model, `qwen2.5:7b-instruct`, served by Ollama. The server is part of the apparatus, and a replay record did not
say which server produced it (it names the provider and the model, not the runtime).

**The change, 2026-10-23 10:57 EDT.** The Ollama app upgraded itself from **0.24.0 to 0.40.9**. The update had
been downloaded earlier and was applied when the app was relaunched, which an `ollama ps` call did after the
server had stopped at about 10:03 (the replay running at the time died with it). The model is unchanged: the
digest is `845dbda0ea48` before and after. Nothing else about the replays changed.

**What was produced on which version.**

| Row | Version | Records |
|---|---|---|
| `llm_only`, `rules_llm` | 0.24.0 | all 50 scored trials (TRIAL-0103 to 0105 on 2026-10-22) |
| `llm_rag` | 0.40.9 | restarted from the start and **paused at 11:21 with 1 record**; the 19 trials made on 0.24.0 before the server stopped are kept in `apps/evaluation/replay_trials_superseded/llm_rag-ollama-0.24.0/`, uncounted |
| `full` | 0.40.9 | not started |

**Why it was paused.** On 0.40.9 the same work was far slower: in 18 minutes `llm_rag` finished one trial, with
single model calls taking two to three and a half minutes, where on 0.24.0 a whole trial took about one minute.
The GPU sat at 100% and 7.5 of its 8.2 GiB were in use (the browser and other programs share it), with part of the
KV cache spilling to the CPU. The load also kept the `DemoHighRequestLatency` alert firing on `checkout` and opened
fault-free incidents, so the replays were stopped before the demo rehearsal. Resuming keeps every finished trial.
The cause of the slowdown (the new runner's defaults, the shared GPU, or both) has not been isolated.

So until `llm_only` and `rules_llm` are rerun on 0.40.9, the four rows are **not like-for-like**, and a
difference between them is not evidence about retrieval or hypotheses alone. The same applies to the shadow
reasoning the hosted app shows: it ran on 0.24.0 until this change.

**Done about it.** The replay launcher now prints the server version when it starts, so a run states what it
ran on. **Not done:** the version is not yet in each record's provider identity, so the resume guard cannot
catch a row that mixes versions; that is the next change to make, together with rerunning the two older rows.
These local-model rows are development evidence either way; the table in the thesis is the Claude run, last.

## 9. An evidence source that is down, behind a stage that never ran

Found in chunk 0 of the held-out campaign (2026-11-30), by two rehearsal trials that were not part of the dataset.

A development-condition memory fault (100 MB on `payment`, which had passed 6 of 6 under rules version 1.2) was
injected twice. Both trials recorded **ABSTAINED**: the correlation scored every hypothesis 0.0 and every feature in
the evidence summary was empty, although the fault had happened (kube-state-metrics shows `OOMKilled`) and Prometheus
had the samples.

**Cause, verified in Core's log and code.** `tempo-0` was in `CrashLoopBackOff` (305 restarts): it is OOM-killed (exit
137, limit 1536Mi) about twenty seconds after each start, while it replays a leftover write-ahead log and flushes a
block. Core resolves an incident's scope (the pods and dependencies to query) with `compute_scope`, which calls
`query_dependency_graph`, which queries Tempo. With Tempo refusing connections, `scope computation failed` for every
incident, the incident has no scope, and the evidence builder has nothing to read. So **a Tempo outage empties the
evidence of every failure class**, not only of the latency and dependency classes that use trace features.

**What was ruled out.** The first suspicion was a restarted target with no metric baseline: the pod had been restarted
shortly before the first trial, and a fresh pod does have far fewer samples. The second trial ran fifteen minutes
later, after the harness had waited out its quiet window, and failed identically, so that is not the cause here (it
remains a real risk in principle, and is not guarded against on that evidence).

This is section 5 again in a new place: an incident that never reached the correlation engine with any evidence is
scored as an abstention, which credits the system with a judgement it did not make. It would have entered the report as
the system failing on memory exhaustion, in the direction that flatters nobody and misdirects everyone.

**Guards.**

- The preflight requires Tempo to be Ready and to answer a trace search, and requires that Core has logged no
  `scope computation failed` in the last ten minutes.
- A trial whose evidence summary has no feature with a value is not an abstention. It is excluded as an apparatus
  failure with that reason (to be implemented as a distinct outcome in the harness, like `NO_DETECTION`, before the
  first pilot).

**Repair (2026-11-30, 22:34 UTC).** `tempo-0` was scaled to 0 and its volume mounted in a temporary pod. Its write-ahead
log held one block dated 3 Nov (`780d6f44-...`), the exact block Tempo logged "completing block" on before every
crash. That one directory was removed; the flushed traces and the fresh empty block were left. Tempo restarted Ready
with no restarts and its trace search answered. **Verified** by an incident that opened afterwards (22:37 UTC, on
`checkout`): six features with values, including the trace-derived `downstream_latency_share`, and the rules ranked
`network_latency` at 0.61. The incident before the repair (22:33 UTC) had none.

Every incident Core opened and every model call the AI worker made while Tempo was down worked from empty evidence;
none of them is evidence about the system.

**Guard implemented.** `evidence_is_empty()` in the harness excludes such a trial with the cause named (branch
`feat/heldout-cells`, `tests/test_empty_evidence.py`).

## 10. An evidence source that fails halfway through a trial

Found in pilot P2 of the held-out campaign (2026-12-01), in TRIAL-7007: a 180 s dependency outage on `inventory`. A
pilot validates the apparatus and counts for nothing, which is what made this the place to find it.

The trial recorded **ABSTAINED** (top score 0.2173, threshold 0.35). Its sibling TRIAL-7006, the same fault on `payment`,
passed with the AI naming `dependency_outage`. The difference was in the evidence: TRIAL-7007 had 3 of 13 features with
a value (`cpu_throttled_pct`, `cpu_usage_ratio`, `memory_peak_ratio`), and was missing exactly the trace-derived ones
TRIAL-7006 had (`downstream_error_origin` 1.0, `downstream_latency_share` 0.9986, `p99_latency_delta` 0.2475). The AI
abstained on thin evidence, which is the right behaviour. The result still would not have been the system's.

**Cause, verified in Prometheus, the kubelet's events and Core's log (all times UTC).** Tempo's working set went from
272 MiB at 06:57:00 to 1259 MiB thirty seconds later and then sat at 1534 MiB, against a limit of 1536 MiB. As it fought
for memory it was throttled (22% of CPU periods at 06:57:30, 54%, 85%, 96%, 98% at 06:59:30) and used its whole core.
Its `/ready` probe, with the chart's default 5 s timeout, failed three times from 06:58:35; the kubelet killed it
(exit 137) at 06:59:05, its third restart of the day, and it was Ready again about a minute later. Core logged 15
failure lines between 06:57:50 and 06:59:27 (`tempo baseline search failed`, `tempo incident search failed`, and a
`scope computation failed` for the trial's second incident), and **none during TRIAL-7001 to 7006**. The trial ran from
06:54:53 to 06:59:27, so the failure covered its last ninety seconds, where the evidence was being enriched and the
snapshot frozen.

The likely trigger is two incidents enriching at the same moment as the harness's snapshot freeze, all searching Tempo
together. That is consistent with the timing and has not been isolated.

**What was ruled out.** CPU as the cause: it saturated, but only after memory hit its limit, so it is the consequence.
A damaged write-ahead log, the cause in section 9: it replayed cleanly on this restart.

**Why nothing caught it.** Section 9's guard excludes a trial only when *every* feature is empty, and three had values.
The preflight checked that Tempo was Ready before the chunk, and it was. Core's context builder logs a failed search and
carries on without the trace features, so neither the incident nor its evidence summary records that it happened. The
between-trial check did stop the chunk afterwards (it found Tempo without endpoints), which saved the next trial, not
this one.

**Guards.**

- A trial is excluded, as an apparatus failure with the cause named, if Core logged a Tempo search failure or a
  scope-computation failure at any point in the trial's own window (`evaluation.trace_store`,
  `LiveHarness.watch_trace_store`, `tests/test_trace_store_failure.py`). It reads Core's log with timestamps over the
  trial's window. **A log that cannot be read excludes the trial too**: completeness cannot then be confirmed, and an
  unverified trial is not one to score. An excluded trial is run again, so exclusion does not shrink the sample.
- Tempo itself is given room and patience (`infra/observability/tempo-values.yaml`, `tests/test_tempo_values.py`): memory
  limit 1536 MiB to 3072 MiB, CPU limit 1 to 2 cores, and liveness and readiness timeouts 5 s to 15 s with a failure
  threshold of 6 instead of 3, so a busy Tempo is neither killed nor taken out of the Service for a slow answer. Requests
  and the endpoint probed are unchanged. This is the first line of defence; the exclusion is the second.

**What the pilot record shows.** TRIAL-7007 stays in the record as it ran, with a correction row in the ledger saying it
is not a result; D2 is piloted again. TRIAL-7001 to 7006 are unaffected (no failure lines in any of their windows).
One of seven pilot trials hit this, so it is not rare enough to leave to the 72 counted trials.

**Not guarded.** A Tempo failure that begins and ends between two enrichment ticks leaves no log line; each tick re-queries
and the next one succeeds, so it does not change the final evidence. A failure outside every trial's window is not a
trial's problem, and the preflight covers the start.

## What is kept, and why

No trial is deleted. A trial excluded for a stated methodological
reason is evidence about the method; deleting it would remove the
record of why it was run wrong. Excluded and superseded trials appear
in the report with their reasons.

This matters most where it is least comfortable. A `failed_deployment`
trial passed at a score of exactly 0.35 against a 0.35 abstention
threshold, and that pass was concealing a defect: a rollout had no
baseline to be compared against, so two of the category's three signals
could never fire. Investigating it produced a 0.825. **A pass at
exactly the threshold is not a result to bank.**

## Standing constraints this places on the evaluation

- The host must stay awake for the length of a trial (~17 minutes).
- A fault can only reach pods on a node running a `chaos-daemon`.
- Trials are spaced by the lookback window, so a suite of N trials
  takes roughly N × 17 minutes regardless of fault duration.
- Detection latency is not comparable across failure classes. The
  kernel reports an OOM kill immediately; latency, dependency and DNS
  faults are visible only through alerts that average over two minutes
  and then hold for thirty seconds. Those figures must be read per
  class, never pooled.
