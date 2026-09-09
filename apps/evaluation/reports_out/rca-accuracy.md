# IncidentGPT evaluation - RCA accuracy (rules only, no AI)

Pipeline configuration: `rules_only`. No LLM and no retrieval are
involved in these numbers; this is the deterministic correlation
pipeline measured on its own, before any AI component is added as
an experimental treatment.

- Correlation version(s): 1.0
- Abstention threshold(s): 0.35
- Total trials: 13

## Results

| Group | Trials | Passed | Abstained | Pass rate | 95% Wilson interval |
|---|---|---|---|---|---|
| Injected faults | 10 | 10 | 0 | 1.000 | 0.722 - 1.000 |
| Negative controls | 3 | 3 | 0 | 1.000 | 0.439 - 1.000 |

False positives on negative controls: **0**

Intervals are Wilson score intervals. At these trial counts the
normal approximation would run outside [0, 1] and collapse to zero
width at a perfect or zero pass rate, claiming a certainty the
sample size does not support.

## By experiment

| Experiment | Trials | Passed | Abstained | Pass rate | 95% Wilson interval |
|---|---|---|---|---|---|
| memory-exhaustion-100MB | 4 | 4 | 0 | 1.000 | 0.510 - 1.000 |
| memory-exhaustion-150MB | 3 | 3 | 0 | 1.000 | 0.439 - 1.000 |
| memory-exhaustion-80MB | 3 | 3 | 0 | 1.000 | 0.439 - 1.000 |
| negative-control | 1 | 1 | 0 | 1.000 | 0.207 - 1.000 |
| negative-control-inventory | 2 | 2 | 0 | 1.000 | 0.342 - 1.000 |

## Trials

| Trial | Experiment | Ground truth | Predicted | Score | Outcome | Snapshot |
|---|---|---|---|---|---|---|
| TRIAL-0001 | memory-exhaustion-100MB | memory_exhaustion | memory_exhaustion | 0.6587 | PASS | EVT-5ac97572-888b-464c-ba3a-f4ea2d8d0040-v1 |
| TRIAL-0003 | negative-control-inventory | (none) | (abstained) | 0.0 | PASS | EVT-61aea717-1ef6-4b8f-b0cb-cd03f7108e9d-v1 |
| TRIAL-0005 | memory-exhaustion-80MB | memory_exhaustion | memory_exhaustion | 0.6589 | PASS | EVT-0251d7f2-e871-4be8-866c-53dc67bf5938-v1 |
| TRIAL-0006 | memory-exhaustion-100MB | memory_exhaustion | memory_exhaustion | 0.6589 | PASS | EVT-e84428f3-2fdb-46a2-aa65-f6033b7c7fdb-v1 |
| TRIAL-0007 | memory-exhaustion-150MB | memory_exhaustion | memory_exhaustion | 0.6589 | PASS | EVT-7ace5e60-f44c-40f5-9752-ba0fcab9ee81-v1 |
| TRIAL-0008 | memory-exhaustion-80MB | memory_exhaustion | memory_exhaustion | 0.65 | PASS | EVT-dedf9273-ea82-4866-b33e-492d2859e90c-v1 |
| TRIAL-0009 | memory-exhaustion-100MB | memory_exhaustion | memory_exhaustion | 0.55 | PASS | EVT-bd54ffc1-664f-49ce-9b65-f21ac63465e3-v1 |
| TRIAL-0010 | memory-exhaustion-150MB | memory_exhaustion | memory_exhaustion | 0.55 | PASS | EVT-c24386de-2294-4cbe-b950-111c5bd56f5f-v1 |
| TRIAL-0011 | memory-exhaustion-80MB | memory_exhaustion | memory_exhaustion | 0.6614 | PASS | EVT-5c98c25f-8a31-4e3b-a974-eb055fae4c57-v1 |
| TRIAL-0012 | memory-exhaustion-100MB | memory_exhaustion | memory_exhaustion | 0.5614 | PASS | EVT-f6934ccf-8f89-4a40-8938-a64e3427a170-v1 |
| TRIAL-0013 | memory-exhaustion-150MB | memory_exhaustion | memory_exhaustion | 0.5614 | PASS | EVT-9af45f91-dfe8-402b-9b01-d07b9b6690cf-v1 |
| TRIAL-0014 | negative-control | (none) | (abstained) | 0.1093 | PASS | EVT-3644f83a-0e67-4481-b1aa-396db6541158-v1 |
| TRIAL-0099 | negative-control-inventory | (none) | (abstained) | 0.0 | PASS | EVT-039c6b11-6f04-49c8-9754-c1b9d2ef0e44-v1 |

## Excluded trials

Recorded but not counted, with the reason stated. They are kept
because a trial excluded for a methodological reason is evidence
about the method.

| Trial | Experiment | Reason |
|---|---|---|
| TRIAL-0002 | negative-control | negative control ran with fault evidence still inside the lookback window |
| TRIAL-0004 | negative-control | negative control ran with fault evidence still inside the lookback window |

## Limitations

Negative controls ran on both `inventory` (never faulted) and
`payment` (the fault target). The payment control is the harder of
the two: its tight 64Mi limit leaves baseline memory ratio around
0.81, which is precisely the shape a memory-exhaustion false
positive would take. With a verified-clean evidence window it
scored 0.109 -- partial memory_pressure activation and nothing
else -- and abstained.

The operational cost of that control is worth noting: payment
OOM-kills on its own between trials, so clean windows for it are
scarce and two earlier attempts were auto-excluded for contaminated
evidence (listed above). A workload tuned to fail readily under
injection is an awkward negative-control target even when it is a
valid one.

Ground truth here is synthetic: faults are injected by Chaos Mesh
into a single-host kind cluster. These results characterise the
evaluated incident classes under controlled conditions and do not
establish equivalent accuracy on arbitrary production incidents.
