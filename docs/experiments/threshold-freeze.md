# The abstention threshold: evidence for the freeze (Task 19)

**Status: PROPOSED. Nothing is frozen.** The threshold in the code is 0.35 (rules version 1.2). Task 19 requires
the final threshold to be selected, recorded with an approval date, approved by the sponsor and locked
before any held-out trial runs. This page is the evidence and the options, with the decision left blank.

## The evidence

`python -m evaluation.cli tune` re-runs every counted trial that reached the correlation engine (50 of
them) offline, from the evidence summary frozen in its trial file, at each threshold, and scores it with the
project's own `score_trial`. Full table: [threshold-sweep.md](../../apps/evaluation/reports_out/threshold-sweep.md).
The re-run is valid because the rules are deterministic: all 18 trials recorded under version 1.2 reproduce
their recorded decision and cause exactly (a test checks it).

| threshold | injected faults diagnosed correctly | wrong cause | abstained | controls: false positives | DNS unknown fault abstained |
|---|---|---|---|---|---|
| 0.25 | 38/41 | 1 | 2 | **4/7** | 0/2 |
| 0.30 | 38/41 | 1 | 2 | 0/7 | 0/2 |
| **0.35 (now)** | **37/41** | 1 | 3 | 0/7 | 0/2 |
| 0.40 | 36/41 | 1 | 4 | 0/7 | 0/2 |
| 0.50 | 30/41 | 1 | 10 | 0/7 | 2/2 |

## What it shows

1. **0.35 is slightly too high for this data.** The lowest top score among faults the rules rank correctly is
   **0.3456** (`TRIAL-0024`), so at 0.35 that fault becomes an abstention. Any threshold in
   **(0.2867, 0.3456]** keeps every correctly ranked fault diagnosed *and* every negative control quiet; the
   highest control scores 0.2867 (`TRIAL-0043`).
2. **That interval is thin.** It is 0.059 wide and rests on 7 negative controls and 41 faults. One more control
   scoring 0.30, or one more fault scoring 0.33, closes it. Any single value inside it is fragile, and the data
   cannot say which is best.
3. **A threshold cannot fix what the rules get wrong confidently.** The one wrong-cause trial scores 0.65. The
   two DNS (unknown-fault) trials score up to 0.45 and only abstain from 0.50 upward, and 0.50 also abstains
   from 7 more real faults than 0.35 does (30/41 against 37/41). Unknown-fault behaviour needs a rules or
   reasoning change (Task 21), not a number.
4. **The controls are easier than the field.** The 7 harness controls ran on a quiet cluster. On 21 and 22 Oct
   the same cluster opened fault-free `checkout` incidents, apparently when the laptop was busy or had just
   woken (consistent with host load; not proven), and at least seven of them named a cause with scores from
   0.37 to 0.81. They have no ground truth, so they are not in the table, but they show the rules can be much
   louder in practice than the quiet-cluster controls suggest.

## Options (not a decision)

- **A. Keep 0.35.** Simplest and already on the record. Costs one development fault (`TRIAL-0024`).
- **B. A value in (0.2867, 0.3456], for example 0.32.** Keeps every development fault and every control, with
  about 0.03 of room on each side. Looks best on this data and is the most exposed to it.
- **C. 0.50 or higher.** The only option that makes the DNS fault abstain, at the price of 7 more abstained
  faults than 0.35. Not recommended unless unknown-fault behaviour outranks accuracy.

## Recommended before freezing

1. Add negative controls (at least 10 more, across services and at different times) and the **CPU-throttling**
   development trials, then re-run `tune`. The CPU class has no live trial yet, and the only controls that
   bound the threshold from below are the 7 above.
2. Choose from the interval and its margin, not from a point estimate, and write down why.
3. Fill in the record below and have the sponsor approve it.
4. Lock it: a test that pins `ABSTAIN_THRESHOLD` and `CORRELATION_VERSION` to the recorded values, so changing
   either means editing the test and this record on purpose.

## Decision record (to be completed; blank until then)

| | |
|---|---|
| Frozen threshold | |
| Rules version it applies to | |
| Chosen on | |
| Evidence | sweep report at commit ... |
| Reason, in one paragraph | |
| Approved by (sponsor) and date | |
| Locked in code (test) at commit | |
