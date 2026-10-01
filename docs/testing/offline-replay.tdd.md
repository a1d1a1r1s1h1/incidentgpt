# TDD evidence: Offline replay mode + ablation comparison (Phase 13)

## Source

Design spec's Evaluation Harness section ("Offline replay mode",
"Comparison conditions" table) and the plan file's Phase 13 line item.
No `*.plan.md`.

Test runner: `.venv/Scripts/python.exe -m pytest`.

## User journeys

1. As a researcher, I can re-run a pipeline configuration against a
   trial's frozen evidence without touching the cluster or waiting
   for a fault to inject.
2. As a researcher, every configuration in the design's comparison
   table (rules-only, LLM-only, LLM+RAG, rules+LLM, full, ML+LLM) is
   scored by the exact same rule, so a difference between rows is a
   difference in the pipeline, not in how it was graded.
3. As a researcher, a configuration I have not supplied credentials
   for is reported as not run, never as a fabricated or silently
   skipped result.
4. As a researcher, a comparison report never averages trials from
   different rule versions into one figure.

## RED / GREEN

| Module | RED | GREEN |
|---|---|---|
| `replay/loader.py` | written and tested together (pure I/O; see note below) | 4 passed |
| `replay/configurations.py` | written and tested together | 10 passed (1 assertion corrected -- see below) |
| `replay/runner.py` | written and tested together; later: real run surfaced a `None`-snapshot crash | 5 passed, then 7 after the fix |
| `reports/compare.py` | written and tested together; later: real run surfaced a version-pooling bug | 6 passed, then 7 after the fix |

Three of these four modules were built with tests written immediately
after the implementation rather than strictly before it, unlike every
other phase's TDD evidence in this project -- the design required
cross-module exploration first (the snapshot file format, the
Reasoning Engine's exact input contract, the trial record schema) to
get the interfaces right, and writing throwaway RED tests against an
interface still being discovered would not have added information.
Each module's tests were run immediately after writing and did catch
real defects (below), which is the property that actually matters.

## Defects this cycle exposed

**In a test assertion, not the code.**
`test_llm_only_never_sees_hypotheses` asserted the word "hypothes"
never appeared in the LLM-only prompt. It does -- `prompt.py` is
honest that correlation ran and found nothing to show
("the correlation engine produced no hypotheses") rather than omitting
the section. Fixed the assertion to check for that exact sentence and
the absence of a scored category, which is what the test actually
meant to guarantee.

**A real crash on real data.** Running replay against all 53 locally
recorded trials crashed on the sixth: `TypeError: unsupported operand
type(s) for /: 'WindowsPath' and 'NoneType'`. Six trials abstained
live, which means they never had a `prediction_incident` and the
harness never called the snapshot endpoint for them --
`evidence_snapshot_id` is `None`, not merely a path that fails to
resolve. `replay_trial` now raises a specific `FileNotFoundError`
naming the trial before ever touching the loader; `replay_all` already
caught that exception type for a different reason (a snapshot deleted
or never copied locally) and now correctly excludes both cases the
same way. A regression test pins this exact shape
(`test_an_abstained_trial_with_no_snapshot_id_raises_a_specific_error`).

**A methodological bug the pre-existing discipline was built to catch,
almost reintroduced.** The first `compare()` grouped live trials by
`pipeline.configuration` alone, pooling 22 trials run under
`correlation_version 1.0` together with 15 run under `1.2` into one
"rules_only: 40/50, 80.0%" figure. `reports/generate.py`'s
`summarize()` already established, in an earlier phase, exactly why
this is wrong: trials from before and after a rule change are not the
same pipeline, and averaging them describes a system that never
existed. Caught before committing by writing the comparison down
before trusting it -- reusing `generate.py`'s own `latest_version()`/
`correlation_version()` fixed it; a regression test
(`test_live_trials_from_an_older_rule_version_are_not_pooled_with_the_current_one`)
pins the correct behaviour. Live `rules_only` is now 14/15 (93.3%,
version 1.2 only) rather than the pooled 40/50.

## A finding, not a defect: evidence drift and evidence loss between live scoring and snapshot freeze

Replaying `rules_only` against all 53 local trials produced 47 scored
results (6 excluded for the reason above). Comparing each replayed
result to what its live trial originally recorded:

```
matched:     42
mismatched:   5
excluded:     6
```

Two mismatches (TRIAL-0022, TRIAL-0026) ran live under
`correlation_version 1.0`, which had only two rules
(memory_exhaustion, cpu_throttling) -- it could not have predicted
`network_latency` or `dependency_outage` because those rules did not
exist yet. Replaying under the current rules producing a different,
now-possible category is expected, not a defect.

The other three (TRIAL-0045, TRIAL-0053, TRIAL-0101) ran live under
the *same* `correlation_version 1.2` as the replay that disagreed with
them -- same rules, same deterministic function, different answer.
Comparing each trial's live-recorded `evidence_summary` against its
frozen snapshot's `evidence_summary.json` explains why: they are not
the same evidence.

- TRIAL-0053 and TRIAL-0101: `p99_latency_delta` and
  `downstream_latency_share` differ in value, drawn from an entirely
  different set of Tempo trace IDs. `oom_killed_count` and other
  Prometheus-derived features match exactly. This is `context/
  builder.py`'s documented behaviour working as designed: the live
  trial scores a fast, deliberately truncated window so diagnosis can
  start early, while `/internal/incidents/{id}/snapshot` rebuilds over
  the full `detected_at -> detected_at+2m` window *at whatever later
  moment it is called* -- the two are different windows by
  construction, not the same query run twice.

- TRIAL-0045 goes further: `downstream_error_origin`,
  `downstream_latency_share`, and `p99_latency_delta` are all present
  and non-null in the live-recorded evidence, and all `None` in the
  frozen snapshot -- not drifted, *absent*. This matches
  `context/snapshot.py`'s own stated reason for existing: "the live
  stores (Prometheus/Loki/Tempo) have finite retention, so re-querying
  them later would not reliably reproduce what IncidentGPT actually
  saw." This trial is the first direct evidence that the risk the
  module's docstring warns about is real: whatever gap elapsed between
  this trial completing and its snapshot being frozen was long enough
  for Tempo to evict the relevant traces.

**What this means for validity, stated plainly:** offline replay does
not (and by the live pipeline's own two-window design, cannot) claim
to reproduce a live trial's exact recorded diagnosis. What it
validates is the diagnosis the *current* rules would reach against
whatever evidence the snapshot actually preserved -- which is either
the same evidence at a later, more complete read (TRIAL-0053,
TRIAL-0101: legitimate and arguably more correct), or measurably less
evidence than the live system had (TRIAL-0045: a real gap, not a
theoretical one). Not fixed in this cycle -- fixing it means changing
*when* `create_snapshot` is called relative to trial completion, which
touches the live harness's own timing rather than anything replay
owns, and is flagged below rather than folded into this phase's scope
without the user's say on cluster/harness changes.

## Live verification

Run for real against the 53 trial records already recorded in this
repository and their frozen snapshots (copied locally via `kubectl cp`
from the pod's PVC into `datasets/snapshots/`, byte-verified against
one trial's recorded `snapshot_hash` before use):

```
$ python -m evaluation.cli replay rules_only
...
replayed 53 trial(s) against 'rules_only', 47 scored, 6 excluded

$ python -m evaluation.cli compare
wrote reports_out/pipeline-comparison.md
  rules_only               14/15 (0.933, 95% CI 0.702-0.988)
  rules_only (replay)      39/47 (0.830, 95% CI 0.699-0.911)
```

No LLM-based configuration was run. `--provider claude` exists and is
wired end to end (`ReasoningEngine(ClaudeProvider())`, constructed but
not called until a diagnosis is actually needed), but running it
requires credentials and spend approval this session does not have --
per the standing constraint, unchanged from every earlier phase.

## Coverage

`pytest --cov=evaluation.replay --cov=evaluation.reports.compare`

| Module | Coverage |
|---|---|
| `replay/loader.py` | 100% |
| `replay/configurations.py` | 97% (the unreachable `ml_llm` dispatch line aside) |
| `replay/runner.py` | 100% |
| `reports/compare.py` | 100% |

## Update: llm_only run for real, against the local model

After `OllamaProvider` was built and verified (see
`reasoning/provider.py`'s own commit), `llm_only` was replayed for
real against all 54 local trials using `qwen2.5:7b-instruct` --
completing this section's earlier promise that the LLM-based rows were
"wired but unexercised":

```
$ python -m evaluation.cli replay llm_only --provider ollama
replayed 54 trial(s) against 'llm_only', 47 scored, 7 excluded

$ python -m evaluation.cli compare
  llm_only (replay)        8/47 (0.170, 95% CI 0.089-0.301)
  rules_only               15/16 (0.938, 95% CI 0.717-0.989)
  rules_only (replay)      39/47 (0.830, 95% CI 0.699-0.911)
```

The headline 17.0% understates what is actually happening: of 47
scored trials, 27 abstained, 12 got a confident answer wrong, and 8
got a confident answer right. `llm_only` sees no correlation
hypotheses and no retrieved runbook knowledge -- reasoning cold over
raw evidence, without either signal, the model abstains more than half
the time, over 25x rules_only's abstention rate on the same trials (2
of 47). Among the 20 trials where it did commit to an answer,
8/20 = 40% were correct -- markedly worse than rules_only's
performance where it commits.

This is exactly the comparison the design spec's ablation table exists
to produce: it isolates what the correlation hypotheses and RAG
retrieval are actually contributing, rather than assuming an LLM
reasoning over evidence alone matches a rules-informed one.
`rules_llm` and `full` (same model, with hypotheses and/or retrieval)
are the next rows worth running to see how much of this gap each
input closes.

## Update: rules_llm run for real, against the local model

Replayed for real against all 54 local trials, same model and
snapshots as `llm_only` above -- the only input that changed is that
`rules_llm` also hands the model the Correlation Engine's ranked
hypotheses:

```
$ python -m evaluation.cli replay rules_llm --provider ollama
replayed 54 trial(s) against 'rules_llm', 47 scored, 7 excluded

$ python -m evaluation.cli compare
  llm_only (replay)        8/47 (0.170, 95% CI 0.089-0.301)
  rules_llm (replay)       34/47 (0.723, 95% CI 0.582-0.831)
  rules_only               15/16 (0.938, 95% CI 0.717-0.989)
  rules_only (replay)      39/47 (0.830, 95% CI 0.699-0.911)
```

Of the 47 scored trials: 34 PASS, 7 FAIL, 6 ABSTAINED -- against
`llm_only`'s 8 PASS, 12 FAIL, 27 ABSTAINED on the identical 47 trials.
Handing the model the deterministic rules' ranked hypotheses, with no
other change, moved accuracy from 17.0% to 72.3% and cut abstention
from 27 trials to 6. That closes most (not all) of the gap to
`rules_only (replay)`'s 83.0% -- this local 7B model's reasoning adds
little on raw evidence alone, but is far more capable once it has a
rules-informed starting hypothesis to confirm, revise, or reject,
which is the four-outcome decision contract's actual job. `llm_rag`
and `full` (RAG retrieval, with and without hypotheses) remain to
isolate what the runbook corpus contributes on top of this.

This run is also the first real exercise of the checkpoint/resume fix
added to `replay_all` (see `replay/runner.py`'s own commit): the host
process was killed mid-run twice against this exact configuration
before that fix existed, losing the full batch both times, and once
after -- the third time, the resumed run picked up at trial 12 of 54
using the 11 records already on disk, rather than repeating them.

## Known gaps

- **Snapshot timing.** As found above, `/internal/incidents/{id}/
  snapshot` is an on-demand call with no fixed relationship to trial
  completion, and Tempo's short retention can beat it. Worth revisiting
  before replay's numbers are quoted as authoritative -- either
  freezing automatically right when a trial's prediction is read
  (closing the gap to near-zero) or accepting and stating the gap
  explicitly per trial. Left as a finding, not fixed, since it touches
  the live harness's timing rather than anything this phase's scope
  covers on its own.
- **LLM-based configurations are wired but unexercised.** `llm_only`,
  `llm_rag`, `rules_llm`, `full` all share one input contract
  (`ReasoningEngine.reason(scope, evidence_summary, correlation_result)`)
  and are unit-tested via the existing `FakeProvider` double -- no new
  reasoning code was needed, since Phase 9/10 already built exactly
  the inputs this ablation table calls for. Running them for real is
  the user's call on credentials and spend, unchanged.
- **`ml_llm` is an honest stub.** Phase 14 (learned correlation) does
  not exist; there is no ML-ranked-hypotheses input to supply, and
  `run_ml_llm()` says so rather than fabricating one.
- **Replay's version label is not surfaced for every row.** The live
  bucket in `compare()` states which `correlation_version` its number
  is drawn from; the replay bucket does not, because `bucket_outcomes`
  itself carries no version field and every `rules_only` replay
  happens to share one version by construction today. This will need
  attention once an LLM-based configuration's replay trials, which
  inherit their `correlation_version` from whichever live trial they
  replayed rather than from anything version-locked, are compared.
