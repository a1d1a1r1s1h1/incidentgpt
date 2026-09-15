# Pipeline configuration comparison

Every configuration is scored against the same ground truth via `scoring.trial.score_trial` -- no configuration is scored by a different rule.

| Configuration | Source | Version | Trials | Pass rate | 95% Wilson interval |
|---|---|---|---|---|---|
| rules_only | live | 1.2 | 15 | 93.3% | [0.702, 0.988] |
| rules_only (replay) | replay | - | 47 | 83.0% | [0.699, 0.911] |
