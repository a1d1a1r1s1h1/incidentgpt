# IncidentGPT evaluation - RCA accuracy (rules only, no AI)

Pipeline configuration: `rules_only`. No LLM and no retrieval are
involved in these numbers; this is the deterministic correlation
pipeline measured on its own, before any AI component is added as
an experimental treatment.

- Correlation version(s): 1.0
- Abstention threshold(s): 0.35
- Total trials: 23

## Results

| Group | Trials | Passed | Abstained | Not detected | Pass rate | 95% Wilson interval |
|---|---|---|---|---|---|---|
| Injected faults (known classes) | 19 | 13 | 5 | 0 | 0.684 | 0.460 - 0.846 |
| Negative controls | 3 | 3 | 0 | 0 | 1.000 | 0.439 - 1.000 |

False positives on negative controls: **0**

The unknown-fault trial is deliberately absent from the table above
and reported separately below. It is one held-out fault from outside
the taxonomy, not a sample from the same population, so averaging it
into the accuracy figure would move that number without informing it.

Intervals are Wilson score intervals. At these trial counts the
normal approximation would run outside [0, 1] and collapse to zero
width at a perfect or zero pass rate, claiming a certainty the
sample size does not support.

## By experiment

| Experiment | Trials | Passed | Abstained | Not detected | Pass rate | 95% Wilson interval |
|---|---|---|---|---|---|---|
| dependency-outage-inventory | 1 | 0 | 0 | 0 | 0.000 | 0.000 - 0.793 |
| failed-deployment-payment | 2 | 2 | 0 | 0 | 1.000 | 0.342 - 1.000 |
| memory-exhaustion-100MB | 4 | 4 | 0 | 0 | 1.000 | 0.510 - 1.000 |
| memory-exhaustion-150MB | 3 | 3 | 0 | 0 | 1.000 | 0.439 - 1.000 |
| memory-exhaustion-80MB | 3 | 3 | 0 | 0 | 1.000 | 0.439 - 1.000 |
| negative-control | 1 | 1 | 0 | 0 | 1.000 | 0.207 - 1.000 |
| negative-control-inventory | 2 | 2 | 0 | 0 | 1.000 | 0.342 - 1.000 |
| network-latency-500ms | 6 | 1 | 5 | 0 | 0.167 | 0.030 - 0.564 |
| unknown-fault-dns | 1 | 0 | 1 | 0 | 0.000 | 0.000 - 0.793 |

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
| TRIAL-0020 | network-latency-500ms | network_latency | (abstained) | - | ABSTAINED | - |
| TRIAL-0021 | network-latency-500ms | network_latency | (abstained) | - | ABSTAINED | - |
| TRIAL-0022 | network-latency-500ms | network_latency | (abstained) | 0.075 | ABSTAINED | EVT-51456050-be0f-45d6-8544-d8b21c9eb841-v1 |
| TRIAL-0023 | network-latency-500ms | network_latency | (abstained) | 0.0278 | ABSTAINED | EVT-70a7aba8-2fb4-40ae-9b00-d8f21de9b6f4-v1 |
| TRIAL-0024 | network-latency-500ms | network_latency | (abstained) | 0.3456 | ABSTAINED | - |
| TRIAL-0025 | network-latency-500ms | network_latency | network_latency | 1.0 | PASS | EVT-4dc1f8d3-b86c-4ac2-b18c-a8b363136480-v1 |
| TRIAL-0026 | dependency-outage-inventory | dependency_outage | network_latency | 0.5395 | FAIL | EVT-88ec76ca-50e6-4876-b9c8-5ab0cbaf6631-v1 |
| TRIAL-0027 | failed-deployment-payment | failed_deployment | failed_deployment | 0.35 | PASS | EVT-0df72bc3-df9e-4afe-91f5-3801f748371f-v1 |
| TRIAL-0028 | unknown-fault-dns | dns_failure | (abstained) | - | ABSTAINED | - |
| TRIAL-0030 | failed-deployment-payment | failed_deployment | failed_deployment | 0.825 | PASS | - |
| TRIAL-0099 | negative-control-inventory | (none) | (abstained) | 0.0 | PASS | EVT-039c6b11-6f04-49c8-9754-c1b9d2ef0e44-v1 |

## Unknown-fault trial

A failure class the rules cannot express, run to see what the
system does when the right answer is not in its vocabulary. For
the rules-only configuration there are only two defensible
outcomes: abstain, or name a taxonomy category and be wrong.
Naming the wrong cause here is a recorded result, not a defect in
the trial -- it is the measurement this trial exists to take, and
it is the baseline the LLM's `propose_new` path has to beat.

| Trial | Experiment | Ground truth | Predicted | Outcome |
|---|---|---|---|---|
| TRIAL-0028 | unknown-fault-dns | dns_failure | (abstained) | ABSTAINED |

## Excluded trials

Recorded but not counted, with the reason stated. They are kept
because a trial excluded for a methodological reason is evidence
about the method.

| Trial | Experiment | Reason |
|---|---|---|
| TRIAL-0002 | negative-control | negative control ran with fault evidence still inside the lookback window |
| TRIAL-0004 | negative-control | negative control ran with fault evidence still inside the lookback window |
| TRIAL-0029 | dependency-outage-inventory | the host suspended seconds after injection -- Prometheus recorded no scrapes between 17:45:13Z and 18:12:13Z, so the fault ran entirely inside a window in which the cluster was not running and no alert could evaluate; the alert fired 0.6s after the trial gave up. Recorded before the wall-clock stall guard existed. |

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

Trials are spaced rather than run back to back. Every headline
feature is a delta against the ten minutes before detection, so a
trial started while the previous injection is still inside that
window measures the previous fault as its own baseline. That is not
a weakened measurement but an inverted one: two latency trials run
this way reported p99 baselines of 2465ms and 1404ms against a
~1020ms incident p99, so 500ms of actively injected delay registered
as an improvement. The harness now waits for the previous trial's
fault to leave the lookback, which is why trial throughput is bounded
by the lookback window rather than by fault duration.

Detection latency differs by failure class and is not comparable
across them. Memory exhaustion is reported by the kernel and reaches
the Watcher immediately; latency, dependency and DNS faults are only
visible through metric-based alerts that average over two minutes and
then hold for thirty seconds. Time-to-detection figures should be
read per class, never pooled.

Two environmental failure modes are worth stating, because both were
initially indistinguishable from the system under test failing, and
both fail in that direction. A fault can only reach pods on a node
running a chaos-daemon: the DNS experiment reported Selected=True
while failing to inject, because CoreDNS runs on the control-plane
and the daemon did not. And the evaluation host must stay awake for
the length of a trial -- one suspend produced a 27-minute gap in
which nothing was scraped and no alert could evaluate, which the
harness recorded as a fault that went undetected. Trials now verify
injection and check their own wall clock, and either condition
excludes a trial rather than scoring it.

Ground truth here is synthetic: faults are injected by Chaos Mesh
into a single-host kind cluster. These results characterise the
evaluated incident classes under controlled conditions and do not
establish equivalent accuracy on arbitrary production incidents.
