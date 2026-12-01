# The held-out campaign: plan, chunks and checkpoints (Tasks 20, 21, 26, 27, 29)

**Status: PLAN. Nothing has run.** The abstention threshold is frozen (tag `freeze-threshold-0.35`); this page plans
what comes after: 72 live trials, 360 replays, and the analysis. It is written to be resumed: every working session is
one **chunk** of about an hour, each ends in a **checkpoint**, and the next session starts from
[heldout-ledger.md](heldout-ledger.md). Estimates are marked; the first pilot and the first replay chunk replace them
with measurements.

## Decisions of the Project Manager (2026-11-30)

| Question | Decision |
|---|---|
| What counts as held-out? | **New conditions only.** No held-out trial uses a recipe that was run in development. |
| How do the live trials run the pipeline? | **AI mode, worker on** (as the system is demonstrated). Rules mode was recommended for like-for-like replays and speed. |
| Model for the replays | `google/gemini-3.8-flash` through the Lovable gateway (what the live system uses). |
| Memory ablation | **Included**: `full_no_memory` is replayed too, so 5 language-model rows x 72 = **360 replays**. |

Consequences of those choices, so they are not a surprise later: every new condition needs a definition and a **pilot**
(about four extra chunks); each live trial spends a Lovable AI call and runs beside a worker; and the memory ablation
needs code that does not exist yet (below).

## What is frozen, and the guard

The campaign is only valid if none of these changes between the first pilot's pre-registration and the last trial. The
chunk runner reads them and refuses to start if any differs from the ledger header.

| Frozen | Value at the freeze |
|---|---|
| Abstention threshold, rules version | 0.35, 1.2 (`tests/test_threshold_freeze.py`, tag `freeze-threshold-0.35`) |
| Reasoning prompt version | 1.1 |
| Runbook corpus | knowledge versions 2026.09.1 (cpu, failed deployment, memory, latency) and 2026.09.2 (dependency outage); retrieval store `postgres`, embedder `hashing-v1` |
| Model | `google/gemini-3.8-flash` via Lovable |
| Core and Watcher images | image IDs recorded in the ledger header at pre-registration |
| Worker | `INCIDENTGPT_REASONING=ai`, lookback 20 minutes (so a stray older incident is never picked up), batch 1 |

A change to the apparatus (a bug in the harness, not in the system under test) is allowed only with an entry in
[evaluation-validity.md](evaluation-validity.md) and a recorded ruling on whether earlier trials still count. A change
to any frozen value ends the campaign and starts a new one with a new tag; results are never pooled across it.

## Design: 72 live trials

Five known failure classes x 10, one unknown fault x 8, negative controls x 14. Each known class has two **cells**
(a condition no development trial used). These are **proposals**: the final list is fixed after the pilots and
pre-registered (a pushed tag) before the first counted trial.

| Cell | Class | Condition | N | Why it is new | Needs |
|---|---|---|---|---|---|
| M1 | memory_exhaustion | 150 MB on `inventory` (128 Mi limit) | 5 | development used `payment` (64 Mi) only | `service` parameter on the memory factory |
| M2 | memory_exhaustion | 200 MB on `checkout` (128 Mi limit) | 5 | new service and size | same |
| L1 | network_latency | 750 ms on `payment`, seen by `checkout` | 5 | the magnitude the catalogue already names as held-out | definition |
| L2 | network_latency | 750 ms on `inventory`, seen by `checkout` | 5 | new service | definition |
| C1 | cpu_throttling | StressChaos 60% on `payment` | 5 | defined, never run live | pilot |
| C2 | cpu_throttling | StressChaos 100% on `inventory` | 5 | defined, never run live | pilot |
| D1 | dependency_outage | `checkout` to `payment` partition, 180 s | 5 | new duration (development: 300 s) | parameter; the pilot must show the alert fires |
| D2 | dependency_outage | `checkout` to `inventory` partition, 180 s | 5 | new duration | same |
| F1 | failed_deployment | `checkout` rolled to a non-existent tag | 5 | new service | definition |
| F2 | failed_deployment | `payment` rolled to an image on an unresolvable registry | 5 | new failure surface (a different pull error) | definition; pilot |
| U1 | unknown fault | DNS partition of the demo namespace from `checkout`, 240 s | 4 | new duration (development: 300 s) | defined |
| U2 | unknown fault | same, 180 s | 4 | new duration | defined |
| N1 | negative control | `checkout`, nothing injected | 14 | `negative-control` is on `payment` and `negative-control-inventory` on `inventory`, so `checkout` is the one service no development control used; spread over at least four separate hours of the day | defined (`negative-control-checkout`) |

Corrections made while building the cells (code: branch `feat/heldout-cells`, `tests/test_catalog_heldout.py`): the
control cannot be on `payment`, because the development control already is; and the unknown fault cannot move to
`payment` or `inventory`, because a DNS partition only produces a visible fault on the service that resolves other
services by name (`checkout`), so its new conditions are durations. Dependency outage has only two possible targets in
this demo, so its "new" is a duration too. If a pilot shows a cell is not really different from a development recipe,
it is dropped or re-defined before pre-registration, not run under a false label. The unknown fault is reported
**separately** from the known-class accuracy, as in the development reports.

The run order is a **seeded shuffle** of the 72 slots, so classes and times of day are mixed and no class runs in one
unbroken block. The seed and the resulting sequence are in the ledger header before trial 1.

## Schedule (estimates)

| Chunk | Count | Work |
|---|---|---|
| 0 | 1 | Clean the baseline; build the new definitions and the chunk runner; one rehearsal pilot through the whole cycle |
| P1-P4 | 4 | Pilots: one per new cell (12), three per chunk. They validate the **apparatus only** (did the fault happen, did an incident open). Not counted. Nothing from a pilot may change a rule, the threshold, the prompt or a runbook |
| (pre-registration) | - | Final cells, sequence, ledger header and a pushed `heldout-design` tag. No trial before it |
| L1-L15 | 14-16 | Five live trials each. **Measured in pilots P1 and P2: 10-13 minutes per trial** (150-250 s of fault, incident and diagnosis, then the harness's 10-minute wait for the previous fault to leave the lookback), not the 17 first assumed (which counted a full 5-minute fault; the harness removes the fault as soon as the incident has converged). Chunk size is set from the measured time: `--trials 5 --minutes 60`. About two extra chunks absorb excluded trials |
| R1-R8 | 6-8 | 360 replays. R1 measures seconds per replay and Lovable credits per replay; the rest is planned from that |
| A | 1 | Analysis, tables, graphs and findings (Task 29) |

About 30 chunks, roughly 30 hours of laptop time (the first estimate, from 17-minute trials, was 37-41). Live chunks and
replay chunks can be interleaved, but a replay only runs on a trial whose snapshot is already backed up.

## One live chunk (60 minutes)

1. **Preflight, minutes 0-5 (automated; the chunk stops if anything fails).** Cluster healthy; `chaos-daemon` on every
   node; no chaos object left in `demo`; the AI worker running with the frozen settings; no incident opened on the
   target in the last 10 minutes; keep-awake on; code at the design tag with a clean tree; every frozen value equal to
   the ledger header; free disk. **Added after chunk 0** (see [evaluation-validity.md](evaluation-validity.md) section
   9): Tempo is Ready and answers a trace search, and Core has logged no `scope computation failed` in the last ten
   minutes (with Tempo down every incident gets an empty evidence summary, whatever the class); Prometheus returns
   samples for the target; kube-state-metrics is up. A trial whose evidence summary is entirely empty is excluded as an
   apparatus failure, never scored as an abstention. **Also learned in chunk 0:** (a) no alert is firing in `demo` and
   none has fired for the target service in the last 10 minutes: `DemoHighRequestLatency` was firing on `checkout`
   continuously, its p95 (0.256 s) sitting on the alert's 250 ms boundary, which opened a `latency_degradation` incident
   every four to five minutes and would keep the quiet window from ever clearing for any cell that targets or observes
   `checkout` (whether that is the laptop being busy or the true baseline is not yet known: it is a pilot question, and
   the alert rule is apparatus that must not be changed to make it go away without a validity entry); (b) the harness
   process runs with `INCIDENTGPT_DIAGNOSIS_MODE=ai`, because it reads its own environment and not Core's: the
   rehearsals recorded `rules_only` only because it was unset. **Also learned in pilot P2** (validity section 10): Tempo
   can fail *during* a trial, after a preflight that passed it: it was killed for failing its probe while its memory
   spiked, Core dropped the trace-derived features, and a trial was recorded ABSTAINED on three features of thirteen.
   The harness now excludes any trial in whose window Core logged a Tempo search failure or a scope-computation
   failure, or whose log it cannot read, and Tempo has 3 GiB, 2 cores and patient probes.
2. **Trials, minutes 5-55.** The next unfinished slots of the sequence, one at a time, each through the harness's own
   quiet-window wait. After each trial the runner reads the record and notes whether it was good or excluded and why.
3. **Checkpoint, minutes 55-60.** See below.
4. **Stop rules.** No new trial is started if one was flagged as stalled (the host slept), Docker restarted, an
   unexplained incident appeared on a target service, Tempo stopped answering, or the cluster went unhealthy. The chunk
   is closed with what it has.

## Checkpointing

What survives an interruption, and where it lives:

| What | Where | How it is protected |
|---|---|---|
| Trial records | `apps/evaluation/heldout_trials/*.json` (tracked; pilots in `pilot_trials/`, ids from 7001) | Written at the end of each trial; an unfinished trial leaves no record and is rerun from the shortfall. Kept apart from the development trials in `trials/` so no held-out record can be mistaken for one |
| Evidence snapshots | the Core pod's `/data/snapshots`, copied to `datasets/snapshots/` (**git-ignored**) | Copied out of the pod and hash-checked against each record's `snapshot_hash` at every checkpoint, then zipped to a backup folder outside the repository. Replays cannot run without them |
| Replay records | `apps/evaluation/replay_trials/<configuration>/` (tracked) | The replay runner already writes one record per trial and skips a trial that already has one |
| Ledger | [heldout-ledger.md](heldout-ledger.md) (tracked) | One row per chunk |

At the end of every chunk:

1. Validate the new trial files (schema, `excluded` and its reason, `snapshot_hash` present).
2. Copy the new snapshots out of the pod and verify each hash; zip them to the backup folder.
3. Append the ledger row: chunk number; UTC start and end; trial ids and outcome (good, or excluded with the reason);
   host events (sleep, Docker restart, alert noise); the versions in force.
4. Commit the trial files and the ledger to the branch `data/heldout-campaign`. **A push is the off-laptop copy** and is
   done on the Project Manager's go.
5. Print the pointer: the next chunk, and which slots it will run.

A chunk is idempotent: starting it again reads the trial directory and the ledger, finds the first slot with no good
trial, and carries on. Nothing is deleted. An excluded trial stays, with its reason, as evidence about the method
(see "What is kept" in the validity document).

## Pilots

A pilot is a real injection on a new cell, run only to answer "did the fault actually occur and was it observable",
using the same signals the harness already checks (`AllInjected`, pod restarts, an incident opening). A cell whose fault
cannot be created is re-defined. A pilot that shows the system missing or misjudging the fault is **not** a reason to
change the system: the rules, threshold, prompt and runbooks are frozen, and the result is simply what the held-out
trial would show.

## Running it

`python -m evaluation.campaign <command>` (code in `apps/evaluation/src/evaluation/campaign/`).

| Command | What it does |
|---|---|
| `status` | Reads files only. Progress per cell, the next slots, and any trial file the ledger does not mention yet |
| `preflight --pilot --cells M1` | Runs the preflight checks above against the live system and stops |
| `chunk --pilot --cells M1,L1 --label P1` | A pilot: the named cells, numbered from 7001, nothing counted, no header needed |
| `chunk --label 3` | A counted chunk: the next slots of the pre-registered sequence. **Refuses to start while the ledger header is blank** |
| `checkpoint --label 4 [--pilot]` | Secures trials whose chunk died before its own checkpoint (everything the ledger does not mention yet) |

**Before a chunk**, in the shell that runs it: on the branch `data/heldout-campaign` with a clean tree (the runner commits
to whatever is checked out, and never pushes); port-forwards to Core (`CORE_URL`, default `localhost:18000`) and
Postgres (`DATABASE_URL`) started from a stable folder; `INCIDENTGPT_INTERNAL_TOKEN` and `INCIDENTGPT_DIAGNOSIS_MODE=ai`
set; the AI worker running. The preflight names whichever of these is missing.

**What it does that the harness does not.** It looks for the previous trial's fault in *every* trials folder (the harness
only looks in the one it is given, so the first trial after switching between pilots and held-out trials would otherwise
not wait for the old fault to leave the lookback). It stops at the first excluded trial, the first record made under
other frozen values, a failed between-trial check or the time budget, and still checkpoints what finished. Ctrl-C does
the same. A chunk label that already has a ledger row is refused before any trial runs.

**Exit codes.** 0: ran as planned and everything was secured. 1: started but stopped early, or a snapshot could not be
secured. 2: refused to start (blank header, taken label, failed preflight, bad arguments).

**Not verified by machine.** The live comparison with the ledger header covers the threshold, rules version, prompt
version, embedder and the image IDs of Core and the watcher. The model is checked on every trial record afterwards. The
worker's own settings (`knowledge_versions`, `retrieval_store`) cannot be read from outside the worker: they are written
in the header at pre-registration and are the owner's to leave unchanged.

## Replays (360)

`python -m evaluation.cli replay <configuration> --provider lovable` for `llm_only`, `rules_llm`, `llm_rag`, `full`
and `full_no_memory`, over the held-out trials' snapshots only, with `--snapshots-dir` pointing at the campaign copy
(the default `datasets/snapshots` of a fresh checkout is empty). The model and the runtime are recorded in each record.

**Prerequisite not yet built (Task 26).** The replay runner accepts a `case_context_for` hook, but the command-line
interface never supplies one, so today a `full` replay sees no memory and is identical to `full_no_memory`. The hook also
does not receive a trial's detection time. It must recall cases as of each trial's `detected_at` and no earlier than the
memory epoch start (the first training case, 2026-11-02), exactly as the live worker does. This is code and tests, can be
done beside the live chunks, and must land before R1.

## Interference rules

- No rule, threshold, prompt, runbook or retrieval change, and no rollout of Core or Watcher, during the campaign.
- The laptop stays awake and plugged in for a chunk; nothing else heavy runs on it.
- Core stays in `ai` mode for the campaign and the demo; the worker's lookback is 20 minutes.
- Existing noise on the cluster (repeating alerts, a second `payment` replica, leftover chaos objects) is cleared and
  confirmed quiet in chunk 0, not worked around.

## Open items

- The seed for the shuffle, and the backup folder outside the repository (chosen at pre-registration).
- A Lovable credit budget: 12 pilots, 72 live diagnoses and 360 replays are all calls; R1 measures the real cost.
- Whether the sponsor wants a progress report at a fixed chunk count.
