# Held-out evaluation: results of the 71 counted live trials

**Status: draft for the owner's review, 5 Dec 2026.** Scope: the 71 counted live trials of the held-out campaign (2 Dec
04:46Z to 5 Dec 00:29Z). The pre-registered design has 72 slots. One of them, F1 slot #66, is open because TRIAL-5072
was excluded on 5 Dec (section 5.3) and has not been re-run, so the campaign stands at 71 of 72. **No replays were run**
(owner's decision, 5 Dec 2026, because of the 10 Dec date), so this report cannot say which component (model,
retrieval or incident memory) causes any difference between two configurations. Every number below is computed from
the trial records on the data branch `data/heldout-campaign` at commit `f4eb719` (the campaign's last checkpoint
`b74b25b` plus the exclusion of TRIAL-5072); section 9 says how to recompute them.

## 1. Summary

| Question | Result | 95% Wilson interval |
|---|---|---|
| Known faults (49): does the full pipeline name the injected class? | 48 of 49 (98.0%) | 89.3% to 99.6% |
| Same question, the rules engine alone, on the same evidence | 49 of 49 (100%) | 92.7% to 100% |
| Negative controls (14): false positives, full pipeline | 3 of 14 (21.4%) | 7.6% to 47.6% |
| Same question, the rules engine alone | 1 of 14 (7.1%) | 1.3% to 31.5% |
| Unknown fault, DNS partition (8): right label, full pipeline and rules alike | 0 of 8 | 0% to 32.4% |

What the data supports:

- On the five known failure classes, under conditions no development trial used, the full pipeline named the injected
  class in 48 of 49 trials. The one miss is TRIAL-5090 (section 3.4).
- **The AI layer did not improve accuracy over the rules engine on this set.** Where they differ it is one trial on the
  known faults (the rules were right, the AI wrong) and two on the negative controls (the rules abstained, the AI named
  a fault). Differences of one and two trials are inside the intervals: they do not show the AI is worse, and they do
  not show it is better.
- **Unknown fault:** both the rules and the AI answered `dependency_outage` in all 8 trials. The AI never abstained and
  never proposed a new class. The 8 trials are repeats of one fault (a DNS partition, at two durations), so "0 of 8"
  is a result for one unknown fault, not a measure across unknown faults.
- 40 further attempts were excluded (36 Tempo race, 1 Tempo race and contaminated window, 1 contaminated window, 2 AI
  fallbacks, one of them TRIAL-5072). Counting the excluded trials as well gives the same picture (section 4).

What these numbers do not cover: the quality of the AI's explanations, whether its answers were grounded in the evidence
and runbooks, and its remediation plans. None of that is scored here. Nor do they say anything about production
incidents (section 6).

## 2. Design and apparatus

**Pre-registration.** The design was fixed and pushed as the tag `heldout-design` on 1 Dec 2026, before the first
counted trial: 13 cells, 72 slots in a seeded shuffle (seed 20261130), code at commit `936e015`. The chunk runner
checked the frozen values and the code against the ledger header before every chunk. Held-out here means new
conditions (a service, a size, a duration or a failure surface that no development trial used), not new failure
classes.

| Cell | Class | Condition | Counted |
|---|---|---|---|
| M1 | memory_exhaustion | 150 MB on `inventory` (128 Mi limit) | 5 |
| M2 | memory_exhaustion | 200 MB on `checkout` (128 Mi limit) | 5 |
| L1 | network_latency | 750 ms on `payment`, seen by `checkout` | 5 |
| L2 | network_latency | 750 ms on `inventory`, seen by `checkout` | 5 |
| C1 | cpu_throttling | StressChaos 60% on `payment` | 5 |
| C2 | cpu_throttling | StressChaos 100% on `inventory` | 5 |
| D1 | dependency_outage | `checkout` to `payment` partition, 180 s | 5 |
| D2 | dependency_outage | `checkout` to `inventory` partition, 180 s | 5 |
| F1 | failed_deployment | `checkout` rolled to a non-existent image tag | 4 (5 planned) |
| F2 | failed_deployment | `payment` rolled to an image on an unresolvable registry | 5 |
| U1 | unknown (DNS) | DNS partition of the demo namespace from `checkout`, 240 s | 4 |
| U2 | unknown (DNS) | same, 180 s | 4 |
| N1 | negative control | `checkout`, nothing injected | 14 |

**Frozen values** (ledger header): abstention threshold 0.35 and rules version 1.2; reasoning prompt 1.1; runbook
knowledge versions 2026.09.1 (cpu, failed deployment, memory, latency) and 2026.09.2 (dependency outage); retrieval store
`postgres` with embedder `hashing-v1`; model `google/gemini-3.8-flash` through the Lovable gateway; worker in AI mode
with a 20 minute lookback and batch 1. Core image
`import-2026-11-30@sha256:e667eae81b9a...`, Watcher image `import-2026-11-30@sha256:3795df75dc99...` (full IDs in
`heldout-ledger.md`).

**One trial.** The harness injects the fault with Chaos Mesh (or does nothing, for the control), waits for the Watcher
to open an incident, lets the worker diagnose it, freezes the evidence snapshot, scores the answer, removes the fault
and then waits ten minutes so the previous fault leaves the next trial's lookback. A trial takes about 203 s from start
to completion (mean over the 71 counted trials; minimum 149 s, maximum 291 s), plus the wait.

**Scoring.** A known-fault trial passes if the predicted class is one of the ground truth's acceptable labels. A
negative control passes if the system abstains; naming any fault is a false positive. For the unknown fault the
acceptable labels are `dns_failure` and `dns_resolution_failure`, and any other answer is recorded as a FAIL; that is a
result, not a defect of the trial.

**Rules versus AI.** Each trial record stores the rules engine's answer (`correlation_result`: `candidate` with its top
hypothesis, or `no_diagnosis` when the top score is under the 0.35 threshold) and the answer of the pipeline that was
actually run (`scoring.predicted_category`). In AI mode the second is the model's answer, given the same evidence and
the rules' hypotheses. Reading both from the same record is what makes the comparison possible without replays. Of the
71 counted trials, all were diagnosed by the AI; the two trials that fell back to rules only, TRIAL-5048 and
TRIAL-5072, are excluded (sections 4 and 5.3).

## 3. Results

### 3.1 By cell

| Cell | Counted | Full pipeline correct | Rules engine correct |
|---|---|---|---|
| M1 memory, inventory | 5 | 4 | 5 |
| M2 memory, checkout | 5 | 5 | 5 |
| L1 latency, payment | 5 | 5 | 5 |
| L2 latency, inventory | 5 | 5 | 5 |
| C1 cpu, payment | 5 | 5 | 5 |
| C2 cpu, inventory | 5 | 5 | 5 |
| D1 dependency, payment | 5 | 5 | 5 |
| D2 dependency, inventory | 5 | 5 | 5 |
| F1 failed deployment, checkout | 4 | 4 | 4 |
| F2 failed deployment, payment | 5 | 5 | 5 |
| U1 unknown DNS, 240 s | 4 | 0 | 0 |
| U2 unknown DNS, 180 s | 4 | 0 | 0 |
| N1 negative control | 14 | 11 | 13 |

For N1, "correct" means abstained. With five trials a cell that is 5 of 5 still has a 95% interval of 56.6% to 100%, so
no single cell supports a claim on its own; the class totals below are the usable figures.

### 3.2 By failure class (known faults)

| Class (cells) | Full pipeline | 95% interval | Rules engine |
|---|---|---|---|
| cpu_throttling (C1, C2) | 10 of 10 | 72.2% to 100% | 10 of 10 |
| dependency_outage (D1, D2) | 10 of 10 | 72.2% to 100% | 10 of 10 |
| failed_deployment (F1, F2) | 9 of 9 | 70.1% to 100% | 9 of 9 |
| memory_exhaustion (M1, M2) | 9 of 10 | 59.6% to 98.2% | 10 of 10 |
| network_latency (L1, L2) | 10 of 10 | 72.2% to 100% | 10 of 10 |
| **All known faults** | **48 of 49** | **89.3% to 99.6%** | **49 of 49** (92.7% to 100%) |

The failed_deployment class has 9 counted trials, not 10, because F1 has 4: TRIAL-5072, a rules-only fallback, was
excluded (section 5.3) and its slot is open.

### 3.3 Negative controls

Eleven of the 14 controls (all on `checkout`, spread from 2 Dec to 4 Dec) were abstentions in both the rules and the AI.
The three AI false positives:

| Trial | Started (UTC) | Rules top score | Rules answer | AI answer |
|---|---|---|---|---|
| TRIAL-5012 | 2 Dec 07:18 | 0.341 | abstain (under 0.35) | network_latency |
| TRIAL-5064 | 4 Dec 00:40 | 0.314 | abstain (under 0.35) | network_latency |
| TRIAL-5065 | 4 Dec 00:53 | 0.675 | network_latency | network_latency |

In TRIAL-5012 and TRIAL-5064 the rules engine abstained correctly and the AI overrode that abstention; TRIAL-5065 is a
false positive for both. All three ran before either payment-pod deletion described in section 5.2.

### 3.4 The one known-fault miss

TRIAL-5090 (M1, 150 MB on `inventory`, started 4 Dec 15:24Z). The rules engine ranked `memory_exhaustion` first at 0.55
(`oom_killed` and `restart_spike`) and `cpu_throttling` second at 0.50; the AI answered `cpu_throttling`. The other four
M1 trials were correct. This trial started 68 minutes after the first payment-pod deletion, while checkout latency was
bursty (section 5.2). I have not established that this mattered, and I cannot rule it out.

### 3.5 The unknown fault

All eight DNS-partition trials (4 at 240 s, 4 at 180 s) produced `dependency_outage` from both the rules and the AI,
with a rules score of 0.45 each time. A DNS partition looks to the evidence like a dependency outage, which is the
nearest class in the taxonomy. The AI had the options to abstain or to propose a new class and used neither.

## 4. Attempts, exclusions and sensitivity

111 trial files were written: 71 counted and 40 excluded.

| Reason | Trials |
|---|---|
| Tempo trace store failed during the trial (Core sent Tempo a zero-width window, section 5.1) | 36 |
| Tempo failure and contaminated lookback window together (TRIAL-5069) | 1 |
| Contaminated lookback window only (TRIAL-5100) | 1 |
| The AI diagnosis failed, so the trial ran as rules-only: TRIAL-5048 (the model errored twice) and TRIAL-5072 (timeout), marked excluded on the owner's instruction on 3 Dec and 5 Dec | 2 |

Attempts per cell (counted plus excluded): F2 21, N1 19, F1 13, M1 9, M2 9, and 5 each for the other eight cells. The
exclusions fall mostly on the failed-deployment cells, the controls and the memory cells. My reading is that the race
depends on how soon after detection the first evidence build runs, which differs by fault type; I have not tested
that. Every excluded attempt except TRIAL-5072 was re-run in the same slot, so every cell reached its pre-registered
count except F1, which has 4 of 5: TRIAL-5072 was excluded after the campaign had finished and its slot has not been
re-run.

**Sensitivity: what if the excluded trials were counted as well?** (TRIAL-5048 and TRIAL-5072 are left out because
they are rules fallbacks, not diagnoses.) The excluded trials have incomplete trace evidence, so this is a check on the
conclusion, not a result.

| Group | Counted only | Counted plus excluded |
|---|---|---|
| Known faults, full pipeline | 48 of 49 | 79 of 81 (97.5%; 91.4% to 99.3%) |
| Known faults, rules engine | 49 of 49 | 80 of 81 (98.8%; 93.3% to 99.8%) |
| Controls, full pipeline false positives | 3 of 14 | 5 of 19 (26.3%; 11.8% to 48.8%) |
| Controls, rules engine false positives | 1 of 14 | 3 of 19 (15.8%; 5.5% to 37.6%) |
| Unknown fault, right label | 0 of 8 | 0 of 9 |

Among the excluded trials the AI missed or raised a false positive in four: TRIAL-5027 and TRIAL-5063 (controls),
TRIAL-5070 (F1) and TRIAL-5100 (U2). The rules engine is at or above the AI in every row, as in the counted set.

On the exclusion guard itself: the first 14 excluded trials were checked on 3 Dec and every one had complete evidence
features (13 of 13) and a scored outcome, which suggests the guard excludes more than it needs to. I did not repeat that
check for the later ones. Whether exclusion could bias the counted set is the owner's open decision (section 8); the
sensitivity table shows the conclusion does not depend on it.

## 5. Validity notes

### 5.1 The Tempo race (37 trials)

Core can send Tempo a zero-width time window (`start == end`, at whole seconds) on an incident's first evidence build.
The harness reads Core's "tempo incident search failed" log lines as an apparatus failure and excludes the trial; later
enrichment ticks usually complete the evidence. This is part of the pre-registered code, so it was kept for the whole
campaign. It cost about 14 minutes per excluded attempt and was the main reason the campaign needed 111 attempts.

### 5.2 Apparatus interventions on 4 Dec (the owner chose each one)

The `payment` pod has a 64 Mi memory limit and idles at 0.87 to 0.88 of it. The memory-exhaustion trials push it over
the 0.9 threshold of the alert `DemoContainerMemoryNearLimit` and it does not come back down by itself. The campaign
preflight refuses to start a chunk while any alert fires, so each time the pod was deleted once and the Deployment
recreated it from the same template. No alert rule, threshold, image, Deployment spec or code was changed.

| When (UTC) | Pod deleted | Trials that started in the next 4 hours |
|---|---|---|
| 4 Dec 14:16:55 | `payment-8b6c6c7c-zwstf` | TRIAL-5089 to 5093 (5 attempts) |
| 4 Dec 21:14:40 | `payment-8b6c6c7c-xpk2j` | TRIAL-5099 to 5111 (13 attempts) |

After each deletion `checkout` p95 latency was bursty (0.24 s to 0.44 s against a normal 0.097 s) for roughly an hour,
which made the preflight refuse on `DemoHighRequestLatency` and, once, left a checkout incident inside the lookback for
about 20 minutes (TRIAL-5100, excluded as contaminated). I did not establish the cause. Of the 15 counted trials that
started in those windows, the AI missed one known fault (TRIAL-5090) and failed the two unknown-fault trials (TRIAL-5091
and 5101), which failed in every other window too; there was no negative-control false positive in either window. The
three false positives happened earlier.

### 5.3 Host events

- The laptop went into Modern Standby twice (3 Dec 21:44 to 23:06 local and 4 Dec 01:10 to 03:55 local) despite the
  keep-awake script. After the first wake DNS was down for a while, and **TRIAL-5072** (F1, 4 Dec 04:17Z) ran with no
  route to the model gateway: the AI diagnosis timed out and the rules fallback answered, correctly
  (`failed_deployment`). The campaign status had counted it, but it is not an AI trial, so it was excluded on the
  owner's instruction on 5 Dec (data commit `f4eb719`). Its evidence and rules-only outcome stay in the record
  (Appendix B). F1 slot #66 is open, so the campaign stands at 71 of 72 counted trials, 4 of 5 in F1.
- TRIAL-5048 (U1, 3 Dec) hit the same kind of fallback for a different, unestablished reason ("the model errored
  twice"), was excluded and re-run as TRIAL-5049.
- On 2 Dec the laptop lost AC power just after chunk 3 and stayed in standby until the next morning. Docker Desktop had
  to be started again on 3 Dec after the Claude session was restarted. On 4 Dec the laptop was restarted at 17:47Z and
  I killed Docker Desktop for about five minutes at 19:16Z while recovering. No trial was running in any of these.
- A DNS outage on 4 Dec also made the push of chunk 37's checkpoint fail; I pushed it by hand afterwards.

### 5.4 Incident memory

108 of the 111 trial records show incident memory switched on. The AI was offered cases in 91 of the 111 records (247
offers) drawn from nine older incidents, and **none of the 247 came from an incident opened by a held-out trial**, so
the trials did not feed each other. Three of the nine are the 28 and 29 Oct demo incidents (`3e401e84`, `c9182cab`,
`315c233d`, offered 35 times), which are older than the pre-registered memory epoch of 2 Nov: the live worker recalled
cases with no `since` cutoff, and the epoch was specified for the replays only. So the live trials had a slightly wider
memory than the pre-registered epoch describes. With the replays dropped this stays a stated limitation.

### 5.5 Tooling changes during the campaign

The driver script that starts the chunks (outside the repository) gained a time-budget stop, a network check before each
chunk and refusal retries. They only decide whether and when a chunk starts. The code under test stayed at the
pre-registered commit, which the preflight verified before every chunk, together with the frozen values, the worker mode
(`ai`), the absence of chaos objects and of firing alerts, and a quiet lookback.

## 6. Limitations

- **Synthetic faults on one host.** Faults are injected by Chaos Mesh into a single-host kind cluster, with a generated
  load. The results describe the evaluated classes under these conditions, not accuracy on real production incidents.
- **Small numbers.** Cells have 4 to 5 trials (the controls 14) and classes 9 or 10, so the intervals are wide
  (section 3). The negative-control false-positive rates, 7.1% for the rules and 21.4% for the AI, have intervals that
  overlap almost completely.
- **One slot short.** The pre-registered design has 72 counted trials and this report has 71, because TRIAL-5072 was
  excluded after the campaign ended and the F1 slot was not re-run. F1 has 4 counted trials instead of 5.
- **No ablation.** The pre-registered replays (five configurations over the 72 snapshots) were dropped on 5 Dec because of
  the 10 Dec date. This is a deviation from the pre-registered design and from the Project Manager's decision of 30 Nov
  to include the memory ablation. The rules-versus-full comparison in this report is the only attribution available, and
  it cannot separate the model from retrieval or memory.
- **One unknown fault, one control service.** The unknown-fault trials are two durations of one DNS partition, and the
  controls ran only on `checkout`. Neither generalises to other unknown faults or to other services.
- **Detection timing is not analysed here** and is not comparable across classes (memory faults reach the Watcher at once;
  latency, dependency and DNS faults wait for averaged metric alerts).
- **The rules and threshold were designed by the team** with knowledge of these failure classes. The conditions are new;
  the classes are not.
- The open validity items in section 8 each move the counts by at most one trial.

## 7. How to read the result

The deterministic correlation engine did well on the five known classes under new conditions (49 of 49), and the AI
layer on top of it matched it on 48 of 49 without improving on it. The one place the AI changed the outcome in a
measurable way was against the rules: it overrode the engine's correct answer once, and overrode its correct abstention
twice on a quiet service. That is a measured risk of the AI layer, and it is the abstention behaviour that the frozen
threshold exists to protect. The AI's value in this system is therefore in what it adds around the diagnosis (explanation,
grounding in runbooks, a remediation plan), which this campaign did not score. The report should say so, and should not
describe the AI as more accurate.

If there is time before 10 Dec, the most useful follow-up is to read the AI's stated reasoning for TRIAL-5090 and for the
three control false positives in the incident records, because that shows why it overrode the rules.

## 8. Open decisions for the owner

1. **TRIAL-5072: decided.** Excluded on 5 Dec on the owner's instruction (data commit `f4eb719`, not yet pushed). Still
   open: whether to run one more F1 trial to fill slot #66 and restore 72 of 72, about 15 minutes with the
   infrastructure up. If it runs, the numbers in sections 1 to 4 and 7 and both appendices must be regenerated.
2. **TRIAL-5048:** it was marked excluded by hand on 3 Dec (commit `509ac73`); its validity entry has not been written.
3. **The Tempo exclusion guard:** keep and report it (what this report does), amend it with a new design tag, or fix
   Core's `end <= start` check.
4. **The two payment-pod deletions:** disclose as in section 5.2, or say how else to report them.
5. **Where this report and the validity entries live.** This report is committed on its own branch of the main
   checkout, not pushed or merged. The analysis scripts are in my scratchpad and are not in the repository.

## 9. Reproducing the numbers

```
python -m evaluation.campaign status        # progress: 71/72 good trials, per-class counts
```

The tables in sections 3 and 4 come from read-only scripts over `apps/evaluation/heldout_trials/TRIAL-5*.json` on
the data branch at `f4eb719`: `rules_vs_ai.py` (section 3), `report_data.py` (sections 3 to 5) and `memory_audit.py`
(section 5.4); the intervals and appendices come from `report_tables.py`. Intervals are Wilson score intervals at 95%.
The generated `evaluation.cli report` output (`rca-accuracy.md`) should not be used as the report for this campaign: its
header says "rules only, no AI" and its Limitations text is the one written for the development runs, although its
headline counts (49 of 50, 11 of 14, generated before TRIAL-5072 was excluded) are the AI's scores.

## Appendix A. The 71 counted trials

Truth is the injected class (none for the negative control). AI is the answer the full pipeline gave; rules is the rules engine's answer on the same record. Outcome is the recorded score of the AI's answer. Times are UTC.

| Trial | Cell | Started (UTC) | Truth | AI answer | Rules answer | Outcome | Source |
|---|---|---|---|---|---|---|---|
| TRIAL-5001 | L2 | 2026-12-02 04:46 | network_latency | network_latency | network_latency | PASS | ai |
| TRIAL-5003 | F2 | 2026-12-02 05:14 | failed_deployment | failed_deployment | failed_deployment | PASS | ai |
| TRIAL-5004 | N1 | 2026-12-02 05:27 | (none) | (abstain) | (abstain) | PASS | ai |
| TRIAL-5005 | U2 | 2026-12-02 05:39 | dns_failure | dependency_outage | dependency_outage | FAIL | ai |
| TRIAL-5006 | L1 | 2026-12-02 05:53 | network_latency | network_latency | network_latency | PASS | ai |
| TRIAL-5007 | M2 | 2026-12-02 06:08 | memory_exhaustion | memory_exhaustion | memory_exhaustion | PASS | ai |
| TRIAL-5008 | N1 | 2026-12-02 06:24 | (none) | (abstain) | (abstain) | PASS | ai |
| TRIAL-5009 | C1 | 2026-12-02 06:37 | cpu_throttling | cpu_throttling | cpu_throttling | PASS | ai |
| TRIAL-5010 | L1 | 2026-12-02 06:51 | network_latency | network_latency | network_latency | PASS | ai |
| TRIAL-5011 | F1 | 2026-12-02 07:05 | failed_deployment | failed_deployment | failed_deployment | PASS | ai |
| TRIAL-5012 | N1 | 2026-12-02 07:18 | (none) | network_latency | (abstain) | FAIL | ai |
| TRIAL-5013 | N1 | 2026-12-03 04:58 | (none) | (abstain) | (abstain) | PASS | ai |
| TRIAL-5025 | F2 | 2026-12-03 07:43 | failed_deployment | failed_deployment | failed_deployment | PASS | ai |
| TRIAL-5026 | L1 | 2026-12-03 07:56 | network_latency | network_latency | network_latency | PASS | ai |
| TRIAL-5028 | N1 | 2026-12-03 08:23 | (none) | (abstain) | (abstain) | PASS | ai |
| TRIAL-5029 | N1 | 2026-12-03 08:36 | (none) | (abstain) | (abstain) | PASS | ai |
| TRIAL-5031 | N1 | 2026-12-03 09:03 | (none) | (abstain) | (abstain) | PASS | ai |
| TRIAL-5032 | F2 | 2026-12-03 09:15 | failed_deployment | failed_deployment | failed_deployment | PASS | ai |
| TRIAL-5035 | M2 | 2026-12-03 09:56 | memory_exhaustion | memory_exhaustion | memory_exhaustion | PASS | ai |
| TRIAL-5037 | M2 | 2026-12-03 10:22 | memory_exhaustion | memory_exhaustion | memory_exhaustion | PASS | ai |
| TRIAL-5038 | C2 | 2026-12-03 10:35 | cpu_throttling | cpu_throttling | cpu_throttling | PASS | ai |
| TRIAL-5039 | F2 | 2026-12-03 10:49 | failed_deployment | failed_deployment | failed_deployment | PASS | ai |
| TRIAL-5040 | D1 | 2026-12-03 11:02 | dependency_outage | dependency_outage | dependency_outage | PASS | ai |
| TRIAL-5041 | L1 | 2026-12-03 11:16 | network_latency | network_latency | network_latency | PASS | ai |
| TRIAL-5042 | D1 | 2026-12-03 11:31 | dependency_outage | dependency_outage | dependency_outage | PASS | ai |
| TRIAL-5043 | C2 | 2026-12-03 11:46 | cpu_throttling | cpu_throttling | cpu_throttling | PASS | ai |
| TRIAL-5044 | N1 | 2026-12-03 11:59 | (none) | (abstain) | (abstain) | PASS | ai |
| TRIAL-5046 | M2 | 2026-12-03 12:26 | memory_exhaustion | memory_exhaustion | memory_exhaustion | PASS | ai |
| TRIAL-5047 | C1 | 2026-12-03 12:39 | cpu_throttling | cpu_throttling | cpu_throttling | PASS | ai |
| TRIAL-5049 | U1 | 2026-12-03 13:43 | dns_failure | dependency_outage | dependency_outage | FAIL | ai |
| TRIAL-5050 | D2 | 2026-12-03 16:06 | dependency_outage | dependency_outage | dependency_outage | PASS | ai |
| TRIAL-5051 | U2 | 2026-12-03 16:20 | dns_failure | dependency_outage | dependency_outage | FAIL | ai |
| TRIAL-5052 | D2 | 2026-12-03 16:43 | dependency_outage | dependency_outage | dependency_outage | PASS | ai |
| TRIAL-5053 | N1 | 2026-12-03 16:57 | (none) | (abstain) | (abstain) | PASS | ai |
| TRIAL-5054 | C2 | 2026-12-03 17:15 | cpu_throttling | cpu_throttling | cpu_throttling | PASS | ai |
| TRIAL-5060 | F1 | 2026-12-03 23:40 | failed_deployment | failed_deployment | failed_deployment | PASS | ai |
| TRIAL-5064 | N1 | 2026-12-04 00:40 | (none) | network_latency | (abstain) | FAIL | ai |
| TRIAL-5065 | N1 | 2026-12-04 00:53 | (none) | network_latency | network_latency | FAIL | ai |
| TRIAL-5066 | U2 | 2026-12-04 01:06 | dns_failure | dependency_outage | dependency_outage | FAIL | ai |
| TRIAL-5067 | U1 | 2026-12-04 01:20 | dns_failure | dependency_outage | dependency_outage | FAIL | ai |
| TRIAL-5068 | M1 | 2026-12-04 01:34 | memory_exhaustion | memory_exhaustion | memory_exhaustion | PASS | ai |
| TRIAL-5077 | F2 | 2026-12-04 09:59 | failed_deployment | failed_deployment | failed_deployment | PASS | ai |
| TRIAL-5078 | D1 | 2026-12-04 10:12 | dependency_outage | dependency_outage | dependency_outage | PASS | ai |
| TRIAL-5079 | N1 | 2026-12-04 10:26 | (none) | (abstain) | (abstain) | PASS | ai |
| TRIAL-5080 | C1 | 2026-12-04 10:38 | cpu_throttling | cpu_throttling | cpu_throttling | PASS | ai |
| TRIAL-5081 | U1 | 2026-12-04 10:52 | dns_failure | dependency_outage | dependency_outage | FAIL | ai |
| TRIAL-5082 | L2 | 2026-12-04 11:08 | network_latency | network_latency | network_latency | PASS | ai |
| TRIAL-5083 | L1 | 2026-12-04 11:21 | network_latency | network_latency | network_latency | PASS | ai |
| TRIAL-5084 | L2 | 2026-12-04 11:35 | network_latency | network_latency | network_latency | PASS | ai |
| TRIAL-5085 | C1 | 2026-12-04 11:49 | cpu_throttling | cpu_throttling | cpu_throttling | PASS | ai |
| TRIAL-5086 | D2 | 2026-12-04 12:03 | dependency_outage | dependency_outage | dependency_outage | PASS | ai |
| TRIAL-5087 | F1 | 2026-12-04 12:19 | failed_deployment | failed_deployment | failed_deployment | PASS | ai |
| TRIAL-5090 | M1 | 2026-12-04 15:24 | memory_exhaustion | cpu_throttling | memory_exhaustion | FAIL | ai |
| TRIAL-5091 | U1 | 2026-12-04 15:43 | dns_failure | dependency_outage | dependency_outage | FAIL | ai |
| TRIAL-5092 | D2 | 2026-12-04 15:57 | dependency_outage | dependency_outage | dependency_outage | PASS | ai |
| TRIAL-5093 | N1 | 2026-12-04 16:15 | (none) | (abstain) | (abstain) | PASS | ai |
| TRIAL-5095 | M1 | 2026-12-04 19:37 | memory_exhaustion | memory_exhaustion | memory_exhaustion | PASS | ai |
| TRIAL-5096 | M2 | 2026-12-04 19:52 | memory_exhaustion | memory_exhaustion | memory_exhaustion | PASS | ai |
| TRIAL-5097 | N1 | 2026-12-04 20:18 | (none) | (abstain) | (abstain) | PASS | ai |
| TRIAL-5098 | C2 | 2026-12-04 20:32 | cpu_throttling | cpu_throttling | cpu_throttling | PASS | ai |
| TRIAL-5099 | D1 | 2026-12-04 21:24 | dependency_outage | dependency_outage | dependency_outage | PASS | ai |
| TRIAL-5101 | U2 | 2026-12-04 22:10 | dns_failure | dependency_outage | dependency_outage | FAIL | ai |
| TRIAL-5102 | C1 | 2026-12-04 22:24 | cpu_throttling | cpu_throttling | cpu_throttling | PASS | ai |
| TRIAL-5103 | L2 | 2026-12-04 22:37 | network_latency | network_latency | network_latency | PASS | ai |
| TRIAL-5104 | F1 | 2026-12-04 22:51 | failed_deployment | failed_deployment | failed_deployment | PASS | ai |
| TRIAL-5105 | D1 | 2026-12-04 23:04 | dependency_outage | dependency_outage | dependency_outage | PASS | ai |
| TRIAL-5106 | L2 | 2026-12-04 23:19 | network_latency | network_latency | network_latency | PASS | ai |
| TRIAL-5108 | M1 | 2026-12-04 23:47 | memory_exhaustion | memory_exhaustion | memory_exhaustion | PASS | ai |
| TRIAL-5109 | M1 | 2026-12-04 23:59 | memory_exhaustion | memory_exhaustion | memory_exhaustion | PASS | ai |
| TRIAL-5110 | C2 | 2026-12-05 00:12 | cpu_throttling | cpu_throttling | cpu_throttling | PASS | ai |
| TRIAL-5111 | D2 | 2026-12-05 00:26 | dependency_outage | dependency_outage | dependency_outage | PASS | ai |

## Appendix B. The 40 excluded trials

Recorded, not counted. The answers are shown only so the sensitivity analysis in section 4 can be checked; for TRIAL-5048 and TRIAL-5072 the answer is the rules-only fallback, not the AI.

| Trial | Cell | Started (UTC) | Reason | AI answer | Rules answer | Outcome |
|---|---|---|---|---|---|---|
| TRIAL-5002 | F2 | 2026-12-02 05:00 | Tempo trace-store failure | failed_deployment | failed_deployment | PASS |
| TRIAL-5014 | F2 | 2026-12-03 05:11 | Tempo trace-store failure | failed_deployment | failed_deployment | PASS |
| TRIAL-5015 | F2 | 2026-12-03 05:24 | Tempo trace-store failure | failed_deployment | failed_deployment | PASS |
| TRIAL-5016 | F2 | 2026-12-03 05:38 | Tempo trace-store failure | failed_deployment | failed_deployment | PASS |
| TRIAL-5017 | F2 | 2026-12-03 05:51 | Tempo trace-store failure | failed_deployment | failed_deployment | PASS |
| TRIAL-5018 | F2 | 2026-12-03 06:04 | Tempo trace-store failure | failed_deployment | failed_deployment | PASS |
| TRIAL-5019 | F2 | 2026-12-03 06:19 | Tempo trace-store failure | failed_deployment | failed_deployment | PASS |
| TRIAL-5020 | F2 | 2026-12-03 06:33 | Tempo trace-store failure | failed_deployment | failed_deployment | PASS |
| TRIAL-5021 | F2 | 2026-12-03 06:47 | Tempo trace-store failure | failed_deployment | failed_deployment | PASS |
| TRIAL-5022 | F2 | 2026-12-03 07:01 | Tempo trace-store failure | failed_deployment | failed_deployment | PASS |
| TRIAL-5023 | F2 | 2026-12-03 07:15 | Tempo trace-store failure | failed_deployment | failed_deployment | PASS |
| TRIAL-5024 | F2 | 2026-12-03 07:29 | Tempo trace-store failure | failed_deployment | failed_deployment | PASS |
| TRIAL-5027 | N1 | 2026-12-03 08:09 | Tempo trace-store failure | network_latency | network_latency | FAIL |
| TRIAL-5030 | N1 | 2026-12-03 08:49 | Tempo trace-store failure | (abstain) | (abstain) | PASS |
| TRIAL-5033 | M2 | 2026-12-03 09:28 | Tempo trace-store failure | memory_exhaustion | memory_exhaustion | PASS |
| TRIAL-5034 | M2 | 2026-12-03 09:42 | Tempo trace-store failure | memory_exhaustion | memory_exhaustion | PASS |
| TRIAL-5036 | M2 | 2026-12-03 10:08 | Tempo trace-store failure | memory_exhaustion | memory_exhaustion | PASS |
| TRIAL-5045 | M2 | 2026-12-03 12:12 | Tempo trace-store failure | memory_exhaustion | memory_exhaustion | PASS |
| TRIAL-5048 | U1 | 2026-12-03 12:52 | AI fallback (rules only) | dependency_outage | dependency_outage | FAIL |
| TRIAL-5055 | F1 | 2026-12-03 17:28 | Tempo trace-store failure | failed_deployment | failed_deployment | PASS |
| TRIAL-5056 | F1 | 2026-12-03 17:43 | Tempo trace-store failure | failed_deployment | failed_deployment | PASS |
| TRIAL-5057 | F1 | 2026-12-03 17:57 | Tempo trace-store failure | failed_deployment | failed_deployment | PASS |
| TRIAL-5058 | F1 | 2026-12-03 18:11 | Tempo trace-store failure | failed_deployment | failed_deployment | PASS |
| TRIAL-5059 | F1 | 2026-12-03 18:24 | Tempo trace-store failure | failed_deployment | failed_deployment | PASS |
| TRIAL-5061 | N1 | 2026-12-03 23:53 | Tempo trace-store failure | (abstain) | (abstain) | PASS |
| TRIAL-5062 | N1 | 2026-12-04 00:12 | Tempo trace-store failure | (abstain) | (abstain) | PASS |
| TRIAL-5063 | N1 | 2026-12-04 00:26 | Tempo trace-store failure | network_latency | network_latency | FAIL |
| TRIAL-5069 | F1 | 2026-12-04 02:03 | Tempo trace-store failure + contaminated lookback window | failed_deployment | failed_deployment | PASS |
| TRIAL-5070 | F1 | 2026-12-04 02:16 | Tempo trace-store failure | network_latency | failed_deployment | FAIL |
| TRIAL-5071 | F1 | 2026-12-04 02:32 | Tempo trace-store failure | failed_deployment | failed_deployment | PASS |
| TRIAL-5072 | F1 | 2026-12-04 04:17 | AI fallback (rules only) | failed_deployment | failed_deployment | PASS |
| TRIAL-5073 | F2 | 2026-12-04 09:02 | Tempo trace-store failure | failed_deployment | failed_deployment | PASS |
| TRIAL-5074 | F2 | 2026-12-04 09:17 | Tempo trace-store failure | failed_deployment | failed_deployment | PASS |
| TRIAL-5075 | F2 | 2026-12-04 09:31 | Tempo trace-store failure | failed_deployment | failed_deployment | PASS |
| TRIAL-5076 | F2 | 2026-12-04 09:45 | Tempo trace-store failure | failed_deployment | failed_deployment | PASS |
| TRIAL-5088 | M1 | 2026-12-04 12:32 | Tempo trace-store failure | memory_exhaustion | memory_exhaustion | PASS |
| TRIAL-5089 | M1 | 2026-12-04 14:54 | Tempo trace-store failure | memory_exhaustion | memory_exhaustion | PASS |
| TRIAL-5094 | M1 | 2026-12-04 19:21 | Tempo trace-store failure | memory_exhaustion | dependency_outage | PASS |
| TRIAL-5100 | U2 | 2026-12-04 21:53 | contaminated lookback window | dependency_outage | dependency_outage | FAIL |
| TRIAL-5107 | M1 | 2026-12-04 23:33 | Tempo trace-store failure | memory_exhaustion | memory_exhaustion | PASS |
