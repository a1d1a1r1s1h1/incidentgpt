# Chaos Mesh fault injection

Chaos Mesh 2.8.4, installed into the `chaos-mesh` namespace with
`values.yaml`. kind nodes run containerd, so the chaos daemon is
configured with `runtime: containerd` and
`socketPath: /run/containerd/containerd.sock` -- with the default
Docker runtime the daemon starts but cannot attach to target
containers.

## Spike: does StressChaos actually OOM-kill the application container?

**Question (Phase 7.2a).** Chaos Mesh injects its own
memory-consuming process into the target container. The cgroup OOM
killer generally picks the largest consumer, so the stressor could
plausibly be killed while the application survives -- which would give
us a fault that looks injected but produces no OOMKilled ground truth.

**Result: StressChaos reliably OOM-kills the application container.**
No fallback in-process fault endpoint is needed.

Run: `memory-exhaustion.yaml` (100MB stressor, 60s) against `payment`
(64Mi limit, ~46Mi baseline usage).

```
19:23:0x  StressChaos applied      (conditions: Selected, AllInjected)
19:23:28  payment container terminated
          reason=OOMKilled exit=137 restartCount 7 -> 8
19:24:0x  TimeUp -> Recovered      (conditions: AllRecovered)
```

**Behavioural note worth keeping in mind for trial design.** The
container is killed *once*, near the start of the window: the pod
restarts, and the stressor dies with the old container rather than
following it into the new one. So a single StressChaos run produces
one clean OOM event, not a sustained crash loop. That is good for
ground truth (one unambiguous fault occurrence per trial) but means
trials wanting repeated kills need repeated injections rather than a
longer `duration`.

## End-to-end chain (Phase 7.3)

The same run exercised the whole pipeline without any manual
`kubectl exec`:

```
StressChaos applied
  -> payment OOMKilled (19:23:28)
  -> Watcher pod/event watch -> POST /internal/incidents/trigger
  -> incident opened          (19:23:29, one second later)
  -> Context Builder evidence + enrichment ticks
  -> Correlation Engine: top_category = memory_exhaustion, score 0.7586
```
