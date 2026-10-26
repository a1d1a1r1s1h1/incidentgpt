# Pipeline configuration comparison

Every configuration is scored against the same ground truth via `scoring.trial.score_trial` -- no configuration is scored by a different rule.

| Configuration | Source | Version | Trials | Pass rate | 95% Wilson interval |
|---|---|---|---|---|---|
| llm_only (replay) | replay | - | 50 | 16.0% | [0.083, 0.285] |
| rules_llm (replay) | replay | - | 50 | 72.0% | [0.583, 0.825] |
| rules_only | live | 1.2 | 18 | 94.4% | [0.742, 0.990] |
| rules_only (replay) | replay | - | 50 | 84.0% | [0.715, 0.917] |
