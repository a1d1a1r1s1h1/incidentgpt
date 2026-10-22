# Abstention threshold sweep (development set)

50 counted trials that reached the correlation engine, each re-run offline through `correlation.engine.correlate` (rules version 1.2) at every threshold below and scored with `score_trial`. Excluded trials and trials that opened no incident are left out.

**Development-set evidence, not a freeze.** The stored trials were run under rule versions 1.0 to 1.2 and are all re-run here with 1.2, which was developed against them. The threshold is frozen only by a recorded decision with the sponsor's approval, before any held-out trial.

| threshold | injected: pass | wrong cause | abstained | controls: false positives | unknown fault: abstained | named a cause |
|---|---|---|---|---|---|---|
| 0.20 | 38/41 | 1 | 2 | 4/7 | 0/2 | 2 |
| 0.25 | 38/41 | 1 | 2 | 4/7 | 0/2 | 2 |
| 0.30 | 38/41 | 1 | 2 | 0/7 | 0/2 | 2 |
| 0.35 | 37/41 | 1 | 3 | 0/7 | 0/2 | 2 |
| 0.40 | 36/41 | 1 | 4 | 0/7 | 0/2 | 2 |
| 0.45 | 35/41 | 1 | 5 | 0/7 | 0/2 | 2 |
| 0.50 | 30/41 | 1 | 10 | 0/7 | 2/2 | 0 |
| 0.55 | 30/41 | 1 | 10 | 0/7 | 2/2 | 0 |
| 0.60 | 20/41 | 1 | 20 | 0/7 | 2/2 | 0 |

## Where the scores sit

- Lowest top score among faults the rules rank correctly: **0.3456** (TRIAL-0024). A threshold above it turns that trial into an abstention.
- Highest top score among negative controls: **0.2867** (TRIAL-0043). A threshold at or below it makes that control a false positive.
- Highest top score among faults ranked to the wrong cause: 0.6500.
- Highest top score among unknown-fault trials: 0.4500.
- A threshold in (0.2867, 0.3456] keeps every correctly ranked fault diagnosed and every control quiet: a margin of 0.0589.
