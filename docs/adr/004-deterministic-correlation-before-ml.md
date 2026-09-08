# ADR-004: Deterministic correlation before learned correlation

## Status
Accepted

## Context
Root-cause correlation could be built as hand-written rules, a trained
classifier, or both. A classifier needs labeled training data, which
this project can only obtain by running Chaos Mesh trials — meaning no
classifier can exist before the system itself has produced evidence.

## Decision
Build deterministic rule signatures first (Phase 6, part of the
zero-AI first milestone). Add a gradient-boosted-tree classifier over
the same evidence features only once enough labeled Chaos Mesh trials
exist (Phase 14), evaluated with held-out scenarios/conditions rather
than random splits of near-duplicate trials.

## Consequences
- The first end-to-end milestone is fully explainable and testable
  without any learned component or LLM.
- The eventual rules-vs-ML-vs-LLM comparison is a legitimate
  experimental contribution rather than an ML module included for its
  own sake.
- Risk: if trial volume stays low, the classifier may never reach a
  fair evaluation — acceptable, since Phase 14 is explicitly optional
  relative to the rules+LLM path.
