# Milestone M2 gate record: first end-to-end pipeline, no AI

Prepared 2026-10-19 for the gate on 28 Oct 2026. This is the evidence for the gate, not the sponsor's
decision: acceptance is the Project Sponsor's (charter, section 2.2).

## The gate

Charter, Table 15 (M2):

> An injected memory-exhaustion fault is detected, scoped, built into evidence, correlated and scored end
> to end with no AI component involved.

If it is not met: go/no-go, drop Objective 6 to recommendation-only and preserve the diagnosis evaluation.

**On the recorded evidence the gate condition is met for memory exhaustion.** Trials for three other
classes (network latency, dependency outage, failed deployment) also exist, with much weaker support (see
below). The live demonstration in front of the sponsor (Trello Task 15, "Demonstrate the M2 pipeline") has not been done.

## Each clause of the gate, with where to see it

One recorded run is followed through: `apps/evaluation/trials/TRIAL-0052.json` (experiment
`memory-exhaustion-100MB`, rule version 1.2, run 2026-09-10 22:55 UTC, 85 seconds).

| Clause | What implements it | In TRIAL-0052 |
|---|---|---|
| An injected memory-exhaustion fault | Chaos Mesh StressChaos, `faults/chaos-mesh/memory-exhaustion.yaml`; parameterised experiments `memory-exhaustion-80MB`, `-100MB`, `-150MB` in `apps/evaluation/src/evaluation/experiments/catalog.py` | `fault.injected: true`, a 100 MB stressor against `demo/payment` for 60 s |
| detected | Watcher (`apps/watcher`) and Incident Detector (`detector/`): fingerprint and de-duplication | `incidents_opened: 1`, incident `7ac834d1-3f15-408f-a791-8ce9fc17ad81` |
| scoped | `detector/scope.py`: pod, node, namespace, deployment and upstream/downstream services | on the incident record (checked in the database): pod `payment-569747db9f-4ljvz`, node `incidentgpt-worker`, namespace `demo`, deployment `payment` |
| built into evidence | Context builder (`context/`), re-enriched on a tick schedule (4 ticks here), frozen as a snapshot with a content hash | snapshot `EVT-7ac834d1-3f15-408f-a791-8ce9fc17ad81-v1`, sha256 `8b4a456408e80b1be23924666d2fafbb3a8ba74d0ca3e28e390d0f40457dccd1` (the same values are stored on the incident in the database) |
| correlated | Deterministic rules, `correlation/rules.py` and `engine.py` (30 tests): ranked, unnormalised scores with evidence references | top hypothesis `memory_exhaustion`, score 0.7556, abstention threshold 0.35 |
| scored | `scoring/trial.py` against the recorded ground truth | `outcome: PASS`, `rca_correct: true`, no false positive |
| no AI component | `pipeline.configuration: rules_only`. The reasoning engine and retrieval are built but not wired into the live pipeline | `pipeline: {configuration: rules_only, correlation_version: 1.2}` |

## Measured accuracy

The repository holds 57 recorded live trial files (through `TRIAL-0106`, the third rehearsal, 2026-10-23, see
below). **54 count** here; 3 are marked `excluded` with a stated methodological reason (listed under the
tables) and are left out, as `evaluation report` also leaves them out. From
`python scripts/trials_by_version.py`. Cells are passed/total (rate; 95% Wilson interval).

| Rule version | injected fault | negative control | unknown fault (held out) |
|---|---|---|---|
| 1.0 | 13/17 (0.765; 0.527-0.904) | 3/3 (1.000; 0.439-1.000) | - |
| 1.1 | 8/9 (0.889; 0.565-0.980) | 2/2 (1.000; 0.342-1.000) | 0/1 (0.000; 0.000-0.793) |
| 1.2 | 16/16 (1.000; 0.806-1.000) | 2/2 (1.000; 0.342-1.000) | 0/1 (0.000; 0.000-0.793) |
| unversioned | 0/2 (0.000; 0.000-0.658) | - | 0/1 (0.000; 0.000-0.793) |

The three excluded trials (no trial is deleted; see `docs/experiments/evaluation-validity.md`):

- `TRIAL-0002` and `TRIAL-0004`: version-1.0 negative controls, both scored FAIL, excluded because they
  "ran with fault evidence still inside the lookback window". A control only measures false positives if
  no fault evidence is left to find, so these two do not measure the rules' false-positive rate.
- `TRIAL-0029`: an unversioned dependency-outage trial, scored ABSTAINED, excluded because the host
  suspended seconds after injection, so the fault ran while the cluster was not running.

Memory exhaustion only, the gate's failure class:

| Rule version | memory exhaustion |
|---|---|
| 1.0 | 10/10 (1.000; 0.722-1.000) |
| 1.1 | 2/3 (0.667; 0.208-0.939) |
| 1.2 | 10/10 (1.000; 0.722-1.000) |

Across all versions, memory exhaustion passed 22 of 23 trials. `evaluation report` (which pools only trials
that share a rule version, and reports the latest) gives the 1.2 row: 16/16 injected faults, 2/2 negative
controls, 0 false positives.

### A second end-to-end run: the rehearsal of 2026-10-20

`TRIAL-0104` (experiment `memory-exhaustion-100MB`, rule version 1.2, `rules_only`) was run on the live
cluster on 2026-10-20 as a rehearsal for the demonstration. It is recorded and counted like any other trial
(no trial is deleted), and it passed: incident `ddaa2e9a-e0ec-4894-b605-005b4e8102ab` opened about 7 seconds
after injection (`incidents_opened: 1`), top hypothesis `memory_exhaustion`, `outcome: PASS`,
`rca_correct: true`, no false positive, 91 seconds in all. Snapshot
`EVT-ddaa2e9a-e0ec-4894-b605-005b4e8102ab-v1`, sha256
`51c7e4a834b4ffa5ed127a6a28e6f6d19516dd23bfc8546d08b570d870098e80`; the incident row in the database
(checked) has the same snapshot id and hash prefix and scope pod `payment-569747db9f-4ljvz`, node
`incidentgpt-worker`, deployment `payment`. The `loadgen` near-limit alert was firing during the run
(see the demo runbook) and did not interfere: the harness selects incidents by the target's fingerprint.

### A third end-to-end run: the second rehearsal of 2026-10-21

`TRIAL-0105` (experiment `memory-exhaustion-100MB`, rule version 1.2, `rules_only`) was run on the live
cluster on 2026-10-21 at 20:04 UTC as the second rehearsal for the demonstration. It is the first trial on
the fixed load generator (changed 2026-10-21 00:33:50 UTC, see
[evaluation-validity.md](../experiments/evaluation-validity.md), section 7). It is recorded and counted like
any other trial (no trial is deleted), and it passed: incident `6d5e883c-2b1c-4284-81e2-6a861790affe` opened
about 7 seconds after the trial started (`incidents_opened: 1`), top hypothesis `memory_exhaustion` (score
0.771), `outcome: PASS`, `rca_correct: true`, no false positive, 89 seconds in all. The evidence window was
clean (no recent fault rows or incidents, nothing waited for). Snapshot
`EVT-6d5e883c-2b1c-4284-81e2-6a861790affe-v1`, sha256
`a4fe04b6038c23a15b9a7b84d9b1c674634871e5fbc45e74e6cbf61d1a3a9ea6`; the incident row in the database
(checked) has the same snapshot id and hash prefix and scope pod `payment-569747db9f-4ljvz`, node
`incidentgpt-worker`, deployment `payment`.

One thing happened to this incident after the trial: on 2026-10-22 the optional shadow worker
([ADR-007](../adr/007-shadow-reasoning-as-a-separate-worker.md)) reasoned about it and appended a
`reasoning_shadow` event. That is outside the gate's path and outside the trial file: the diagnosis, the score
and `pipeline.configuration` (`rules_only`) are the rules', and the shadow result is labelled as such wherever
it is shown.

### A fourth end-to-end run: the third rehearsal of 2026-10-23

`TRIAL-0106` (experiment `memory-exhaustion-100MB`, rule version 1.2, `rules_only`) was run on the live
cluster on 2026-10-23 at 18:39 UTC (14:39 EDT), six days before the demonstration (Thursday 29 October), on the cluster as it stood after a
cold boot at 13:22 EDT the same day. It is the first trial on the Core image rebuilt on 2026-10-22 (the shadow API field). It is
recorded and counted like any other trial (no trial is deleted), and it passed: incident
`04947b19-fbe1-4b62-bd5e-a8a438b33ec3` opened about 8 seconds after the trial started (`incidents_opened: 1`),
top hypothesis `memory_exhaustion` (score **0.550**), `outcome: PASS`, `rca_correct: true`, no false positive, 85
seconds in all against a 495 second budget, not stalled. The evidence window was clean (no recent fault rows
or incidents, nothing waited for). Snapshot `EVT-04947b19-fbe1-4b62-bd5e-a8a438b33ec3-v1`, sha256
`60e0d1cf67d29b214fc374c314d8062984af8843a3f6b4ebed91dd19d3f26b17`; the incident row in the database
(checked) has the same snapshot id and hash prefix and scope pod `payment-569747db9f-4ljvz`, node
`incidentgpt-worker`, deployment `payment`.

Two things differ from `TRIAL-0105`, and are stated rather than smoothed over:

- **The score is lower, and that is normal.** 0.550 is made of `oom_killed` (0.45) and `restart_spike` (0.10).
  `TRIAL-0105`'s 0.771 had a third signal, `memory_pressure` (0.221), which only fires when a metric scrape lands
  near the peak before the pod is killed; `TRIAL-0104` scored exactly 0.550 for the same reason. Both are 0.20 or
  more above the 0.35 abstention threshold. The score for this fault is somewhere between 0.55 and 0.77
  depending on scrape timing.
- **A second incident opened, on `checkout`.** At 18:40:10 UTC (`demo:checkout:latency_degradation:...`, incident
  `881a2fe3-6566-4e1a-a13b-ab4b3c160362`) the rules also ranked `memory_exhaustion` for the upstream service,
  with a score of 0.783. `checkout` calls `payment`, and the evidence for its scope includes the downstream OOM
  kill (`oom_killed_count` 1, `restart_delta` 1, `memory_peak_ratio` 0.88), with `memory_pressure` firing. The
  category is right (the root cause is the downstream memory exhaustion) but the incident is on the symptom, not
  the faulty pod. The harness selects incidents by the target's fingerprint, so it is not in the trial
  (`incidents_opened: 1`); it appears in the console list, and the demo incident is the one whose workload is
  `payment`. Neither earlier rehearsal produced it, probably because the `DemoHighRequestLatency` alert on
  `checkout` did not fire in those windows; that was not investigated.

Conditions during the run, for a reader weighing it: Prometheus counts one skipped round of rule evaluations every
6 minutes on this host, but no scrape target went without a fresh sample for more than 33 seconds in the 14
minutes checked, so the metrics the evidence is built from were intact. The memory fault is detected from the
Kubernetes OOM event, not a Prometheus rule.

## What these numbers do and do not show

1. **They are development-set results, not held-out ones.** The rules changed between versions (1.0 to
   1.1 to 1.2) after failures were examined, and the later versions were then run on the same fault
   recipes. A pass rate that rose from 0.765 to 1.000 across those versions measures the rules fitting the
   faults they were developed against. The held-out evaluation comes after the threshold is frozen (Trello
   Task 19; charter: frozen "before any held-out evaluation runs"). Nothing here should be quoted as the
   system's accuracy.
2. **The samples are small.** 15/15 still allows a true rate as low as 0.80 at 95%. The charter plans 72 live
   trials (Task 27).
3. **Version 1.1 had a memory-exhaustion failure** (2/3), so the rule changes were not monotonic
   improvements on the gate's own class. Version 1.2 recovered it (9/9).
4. **There are very few negative controls, so false positives are barely measured.** Counting only the
   valid ones: 3 for version 1.0, 2 for 1.1 and 2 for 1.2, with no false positive among them. Two more
   version-1.0 controls did score FAIL, but they are excluded because they ran with fault evidence still
   in the window (see above); they say the harness once let a control run on a dirty baseline, not
   that the rules produce false positives at 2 in 5. Three or two controls cannot rule out a real
   false-positive rate (3/3 allows a true rate as low as 0.44 at 95%).
5. **The unknown-fault trial (DNS partition, outside the taxonomy) failed under both versioned rule sets:**
   the rules named a known category rather than abstaining. The one unversioned trial abstained, which the
   harness does not score as a pass. The charter's intended answer for an unknown fault is "propose new" or
   abstain, which needs the reasoning layer (Task 21). Changing the rules to fit this one trial would repeat
   the problem in point 1.
6. **Four early trials carry no rule version** (they predate recording it) and are left out of pooled
   statistics by `evaluation report`; they are shown above for completeness. One of the four is the
   excluded `TRIAL-0029`; of the remaining three, two are injected faults that abstained and one is the
   unknown-fault (DNS) trial.
7. **Network latency and dependency outage are weakly supported.** Their version-by-version counts are one
   or two trials each; see `apps/evaluation/reports_out/pipeline-comparison.md` for the live and replayed
   configurations.

The threats to validity that this harness has already hit, and the guards built, are in
`docs/experiments/evaluation-validity.md`.

## Open before the gate

- [ ] The live demonstration: inject, detect, scope, build evidence, correlate and score, in front of the
      sponsor, recorded (Trello Task 15, last item). How to run it, what to show for each clause and
      what to check first are in [m2-demo-runbook.md](m2-demo-runbook.md); the commands are in
      `docs/running-locally.md` ("Running trials"); the cluster, Watcher and Core must be up.
- [ ] Sponsor acceptance of this record (and a decision whether the go/no-go consequence applies; on this
      evidence it does not).
- [ ] The Sprint 3 cards on the board match the repository (updated 2026-10-19, with two items left for a
      human: "Review all runbooks" and the demonstration).

## Reproducing the numbers

```bash
.venv/Scripts/python scripts/trials_by_version.py                      # the tables above (excluded trials left out, and listed)
.venv/Scripts/python scripts/trials_by_version.py --include-excluded   # the same with all 56 files counted
.venv/Scripts/python -m evaluation.cli report                          # the latest-version report, reports_out/
.venv/Scripts/python -m evaluation.cli compare                         # live and replayed configurations
```

The trial files in `apps/evaluation/trials/` are the source of truth; every figure above is computed from
them with the evaluation package's own Wilson-interval code.

## Corrections

- **2026-10-20.** The first version of this record (merged the same day) counted all 54 trial files,
  including the 3 marked `excluded`, because `scripts/trials_by_version.py` did not check that flag. That
  gave version 1.0 a negative-control rate of 3/5 and a claim that it "produced two false positives in
  five negative controls", and the unversioned injected faults 0/3. The two failing controls are
  `TRIAL-0002` and `TRIAL-0004`, which the project had already excluded for running on a contaminated
  baseline. The tables and caveats above are corrected (3/3 and 0/2). **The gate conclusion is unchanged**:
  none of the excluded trials is a memory-exhaustion trial, so memory exhaustion was 19 of 20 either way
  (20 of 21 with the rehearsal, `TRIAL-0104`, added the same day, 21 of 22 with the second rehearsal,
  `TRIAL-0105`, added on 2026-10-22, and 22 of 23 with the third, `TRIAL-0106`, added on 2026-10-23).
