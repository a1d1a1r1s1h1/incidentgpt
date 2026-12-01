# Held-out campaign ledger

The record of the campaign in [heldout-campaign.md](heldout-campaign.md): a header fixed at pre-registration, then one
row per chunk, appended at that chunk's checkpoint. A row is never edited afterwards; a correction is a new row that says
what it corrects. Times are UTC.

**Status: not started. The header below is still blank.** It is filled in, committed and tagged (`heldout-design`)
before the first counted trial; the chunk runner refuses to start while any value here differs from the running system.

## Header (fixed at pre-registration)

| | |
|---|---|
| Design tag and commit | |
| Frozen threshold, rules version | 0.35, 1.2 (tag `freeze-threshold-0.35`) |
| Reasoning prompt version | 1.1 |
| Runbook knowledge versions | 2026.09.1 (cpu, failed deployment, memory, latency); 2026.09.2 (dependency outage) |
| Retrieval store, embedder | `postgres`, `hashing-v1` |
| Model | `google/gemini-3.8-flash` via Lovable |
| Core image ID | |
| Watcher image ID | |
| Worker settings | `INCIDENTGPT_REASONING=ai`, lookback 20 min, batch 1 |
| Memory epoch start | |
| Shuffle seed | |
| Sequence (72 slots) | |
| Snapshot backup folder | |

The same header in a form the chunk runner can check (`evaluation.campaign.plan.read_header`). Every value is `null`
until pre-registration, and the runner refuses to run a counted chunk while any is. `sequence` is the order of the 72
cells, `sequence_digest` its sha256, and `sequence_seed` the seed that produced it.

```json
{
  "design_commit": null,
  "abstain_threshold": null,
  "correlation_version": null,
  "prompt_version": null,
  "knowledge_versions": null,
  "embedder": null,
  "retrieval_store": null,
  "model": null,
  "core_image_id": null,
  "watcher_image_id": null,
  "memory_epoch_start": null,
  "sequence_seed": null,
  "sequence": null,
  "sequence_digest": null
}
```

## Chunks

| Chunk | Start | End | Trials (id: cell, outcome) | Excluded (id: reason) | Host events | Commit |
|---|---|---|---|---|---|---|
| 0 | 2026-11-30 22:12 | 2026-11-30 22:35 | None counted. Two rehearsals on a development condition (`memory-exhaustion-100MB`; records kept outside the repository): TRIAL-9001 and TRIAL-9002, both ABSTAINED | Both are apparatus failures, not results: the evidence summary was empty (Tempo down, so scope computation failed for every incident; validity section 9) | `tempo-0` crash-looping since the Docker restart. Baseline cleaned: 3 finished chaos objects removed, `payment` scaled to 1 and rolled. Checkpoint mechanics verified: snapshot copied out of the pod, hash equal to the record's, zipped | the commit that adds this row |
| P1 | 2026-12-01 05:31 | 2026-12-01 06:01 | TRIAL-7001: M1, PASS; TRIAL-7002: L1, PASS; TRIAL-7003: C1, PASS | none | none | code e38b0cd |
| P2 | 2026-12-01 06:12 | 2026-12-01 06:59 | TRIAL-7004: L2, PASS; TRIAL-7005: C2, PASS; TRIAL-7006: D1, PASS; TRIAL-7007: D2, ABSTAINED | none | chunk stopped: Tempo answers: could not find out: kubectl get --raw: Error from server (ServiceUnavailable): no endpoints available for service "tempo"; no scope failures in Core's log: 'scope computation failed' appears 1 time(s) in the last 10 minutes | code eb498f5 |
| P2 (correction) | 2026-12-01 06:54 | 2026-12-01 06:59 | none | TRIAL-7007: the D2 ABSTAINED in row P2 is not a result. Tempo's searches failed during the trial's last ninety seconds (15 failure lines in Core's log, 06:57:50 to 06:59:27 UTC), so the trace-derived features were missing and the AI abstained on 3 of 13. It was recorded as ABSTAINED because the empty-evidence guard only fires when every feature is empty (validity section 10). D2 is piloted again; TRIAL-7004 to 7006 are unaffected | Tempo's memory hit its 1536 MiB limit and the kubelet killed it at 06:59:05 UTC (its third restart). Hardened on kind at 07:15 UTC: memory 3072 MiB, CPU 2 cores, probes 15 s x 6 failures (PR 48) | code eb498f5 |
| P2b | 2026-12-01 07:36 | 2026-12-01 07:52 | TRIAL-7008: D2, PASS; TRIAL-7009: F2, PASS | none | none | code 82e8ec0 |
| P3 | 2026-12-01 08:03 | 2026-12-01 08:47 | TRIAL-7010: M2, PASS; TRIAL-7011: U1, FAIL; TRIAL-7012: U2, FAIL; TRIAL-7013: F1, PASS | none | none | code 7d9e30f |
