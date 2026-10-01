# Pipeline configuration comparison

Every configuration is scored against the same ground truth via `scoring.trial.score_trial` -- no configuration is scored by a different rule.

| Configuration | Source | Version | Trials | Pass rate | 95% Wilson interval |
|---|---|---|---|---|---|
| llm_only (replay) | replay | - | 47 | 17.0% | [0.089, 0.301] |
| rules_llm (replay) | replay | - | 47 | 72.3% | [0.582, 0.831] |
| rules_only | live | 1.2 | 16 | 93.8% | [0.717, 0.989] |
| rules_only (replay) | replay | - | 47 | 83.0% | [0.699, 0.911] |
