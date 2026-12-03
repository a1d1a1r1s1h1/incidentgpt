# Held-out campaign ledger

The record of the campaign in [heldout-campaign.md](heldout-campaign.md): a header fixed at pre-registration, then one
row per chunk, appended at that chunk's checkpoint. A row is never edited afterwards; a correction is a new row that says
what it corrects. Times are UTC.

**Status: pre-registered on 2026-12-01 (tag `heldout-design`); no counted trial has run yet.** The header below was
filled in, committed and tagged before the first counted trial; the chunk runner refuses to start while any value here
differs from the running system.

## Header (fixed at pre-registration)

| | |
|---|---|
| Design tag and commit | `heldout-design` (the commit that adds this header), on code `936e01579245` |
| Frozen threshold, rules version | 0.35, 1.2 (tag `freeze-threshold-0.35`) |
| Reasoning prompt version | 1.1 |
| Runbook knowledge versions | 2026.09.1 (cpu, failed deployment, memory, latency); 2026.09.2 (dependency outage) |
| Retrieval store, embedder | `postgres`, `hashing-v1` |
| Model | `google/gemini-3.8-flash` via Lovable |
| Core image ID | `docker.io/library/import-2026-11-30@sha256:e667eae81b9ab78aa6d4766aa7f52e17601dc4aadeac01cf72987d7a763c2f32` |
| Watcher image ID | `docker.io/library/import-2026-11-30@sha256:3795df75dc99d801c94642f3bf77ae7f845a2d2942d889111ade6efe8be217d0` |
| Worker settings | `INCIDENTGPT_REASONING=ai`, lookback 20 min, batch 1 |
| Memory epoch start | 2026-11-02 |
| Shuffle seed | 20261130 (the first seed from 20261130 whose order never runs one class more than 4 times in a row) |
| Sequence (72 slots) | L2 F2 N1 U2 L1 M2 N1 C1 L1 F1 N1 N1 F2 L1 N1 N1 N1 F2 M2 M2 C2 F2 D1 L1 D1 C2 N1 M2 C1 U1 D2 U2 D2 N1 C2 F1 N1 N1 U2 U1 M1 F1 F2 D1 N1 C1 U1 L2 L1 L2 C1 D2 F1 M1 U1 D2 N1 M1 M2 N1 C2 D1 U2 C1 L2 F1 D1 L2 M1 M1 C2 D2 (sha256 `06aa6dfdabb01f6f...`) |
| Snapshot backup folder | `Z:\incidentgpt-workspace\heldout-backups` |

The same header in a form the chunk runner can check (`evaluation.campaign.plan.read_header`). Every value is `null`
until pre-registration, and the runner refuses to run a counted chunk while any is. `sequence` is the order of the 72
cells, `sequence_digest` its sha256, and `sequence_seed` the seed that produced it.

```json
{
  "design_commit": "936e015792453174eadc5b6e835a88c49ef93a69",
  "abstain_threshold": 0.35,
  "correlation_version": "1.2",
  "prompt_version": "1.1",
  "knowledge_versions": "2026.09.1 (cpu_throttling, failed_deployment, memory_exhaustion, network_latency); 2026.09.2 (dependency_outage)",
  "embedder": "hashing-v1",
  "retrieval_store": "postgres",
  "model": "google/gemini-3.8-flash",
  "core_image_id": "docker.io/library/import-2026-11-30@sha256:e667eae81b9ab78aa6d4766aa7f52e17601dc4aadeac01cf72987d7a763c2f32",
  "watcher_image_id": "docker.io/library/import-2026-11-30@sha256:3795df75dc99d801c94642f3bf77ae7f845a2d2942d889111ade6efe8be217d0",
  "memory_epoch_start": "2026-11-02",
  "sequence_seed": 20261130,
  "sequence": ["L2", "F2", "N1", "U2", "L1", "M2", "N1", "C1", "L1", "F1", "N1", "N1", "F2", "L1", "N1", "N1", "N1", "F2", "M2", "M2", "C2", "F2", "D1", "L1", "D1", "C2", "N1", "M2", "C1", "U1", "D2", "U2", "D2", "N1", "C2", "F1", "N1", "N1", "U2", "U1", "M1", "F1", "F2", "D1", "N1", "C1", "U1", "L2", "L1", "L2", "C1", "D2", "F1", "M1", "U1", "D2", "N1", "M1", "M2", "N1", "C2", "D1", "U2", "C1", "L2", "F1", "D1", "L2", "M1", "M1", "C2", "D2"],
  "sequence_digest": "06aa6dfdabb01f6f3b466789319bedab6fb4de0630fafdb654342410178bae96"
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
| 1 | 2026-12-02 04:46 | 2026-12-02 05:02 | TRIAL-5001: L2, PASS | TRIAL-5002: the trace store (Tempo) failed during the trial: Core logged 2 failure line(s) between 05:00:06 and 05:01:13 UTC (tempo incident search failed x2). The trace-derived evidence is missing or partial, so the diagnosis was made on incomplete evidence: an apparatus failure, not an abstention | chunk stopped: TRIAL-5002 was excluded: the trace store (Tempo) failed during the trial: Core logged 2 failure line(s) between 05:00:06 and 05:01:13 UTC (tempo incident search failed x2). The trace-derived evidence is missing or partial, so the diagnosis was made on incomplete evidence: an apparatus failure, not an abstention | code 0f1bb06 |
| 2 | 2026-12-02 05:14 | 2026-12-02 06:10 | TRIAL-5003: F2, PASS; TRIAL-5004: N1, PASS; TRIAL-5005: U2, FAIL; TRIAL-5006: L1, PASS; TRIAL-5007: M2, PASS | none | none | code c502084 |
| 3 | 2026-12-02 06:24 | 2026-12-02 07:21 | TRIAL-5008: N1, PASS; TRIAL-5009: C1, PASS; TRIAL-5010: L1, PASS; TRIAL-5011: F1, PASS; TRIAL-5012: N1, FAIL | none | none | code 56f6d8b |
| 4 | 2026-12-03 04:58 | 2026-12-03 05:13 | TRIAL-5013: N1, PASS | TRIAL-5014: the trace store (Tempo) failed during the trial: Core logged 1 failure line(s) between 05:11:06 and 05:11:06 UTC (tempo incident search failed x1). The trace-derived evidence is missing or partial, so the diagnosis was made on incomplete evidence: an apparatus failure, not an abstention | chunk stopped: TRIAL-5014 was excluded: the trace store (Tempo) failed during the trial: Core logged 1 failure line(s) between 05:11:06 and 05:11:06 UTC (tempo incident search failed x1). The trace-derived evidence is missing or partial, so the diagnosis was made on incomplete evidence: an apparatus failure, not an abstention | code e330522 |
| 5 | 2026-12-03 05:24 | 2026-12-03 05:27 | none | TRIAL-5015: the trace store (Tempo) failed during the trial: Core logged 2 failure line(s) between 05:24:41 and 05:25:05 UTC (tempo incident search failed x2). The trace-derived evidence is missing or partial, so the diagnosis was made on incomplete evidence: an apparatus failure, not an abstention | chunk stopped: TRIAL-5015 was excluded: the trace store (Tempo) failed during the trial: Core logged 2 failure line(s) between 05:24:41 and 05:25:05 UTC (tempo incident search failed x2). The trace-derived evidence is missing or partial, so the diagnosis was made on incomplete evidence: an apparatus failure, not an abstention | code 4482bbb |
| 6 | 2026-12-03 05:38 | 2026-12-03 05:40 | none | TRIAL-5016: the trace store (Tempo) failed during the trial: Core logged 2 failure line(s) between 05:38:25 and 05:39:07 UTC (tempo incident search failed x2). The trace-derived evidence is missing or partial, so the diagnosis was made on incomplete evidence: an apparatus failure, not an abstention | chunk stopped: TRIAL-5016 was excluded: the trace store (Tempo) failed during the trial: Core logged 2 failure line(s) between 05:38:25 and 05:39:07 UTC (tempo incident search failed x2). The trace-derived evidence is missing or partial, so the diagnosis was made on incomplete evidence: an apparatus failure, not an abstention | code 948d915 |
| 7 | 2026-12-03 05:50 | 2026-12-03 05:53 | none | TRIAL-5017: the trace store (Tempo) failed during the trial: Core logged 2 failure line(s) between 05:51:04 and 05:52:01 UTC (tempo incident search failed x2). The trace-derived evidence is missing or partial, so the diagnosis was made on incomplete evidence: an apparatus failure, not an abstention | chunk stopped: TRIAL-5017 was excluded: the trace store (Tempo) failed during the trial: Core logged 2 failure line(s) between 05:51:04 and 05:52:01 UTC (tempo incident search failed x2). The trace-derived evidence is missing or partial, so the diagnosis was made on incomplete evidence: an apparatus failure, not an abstention | code ff68450 |
| 8 | 2026-12-03 06:04 | 2026-12-03 06:08 | none | TRIAL-5018: the trace store (Tempo) failed during the trial: Core logged 2 failure line(s) between 06:04:54 and 06:05:05 UTC (tempo incident search failed x2). The trace-derived evidence is missing or partial, so the diagnosis was made on incomplete evidence: an apparatus failure, not an abstention | chunk stopped: TRIAL-5018 was excluded: the trace store (Tempo) failed during the trial: Core logged 2 failure line(s) between 06:04:54 and 06:05:05 UTC (tempo incident search failed x2). The trace-derived evidence is missing or partial, so the diagnosis was made on incomplete evidence: an apparatus failure, not an abstention | code ca8d708 |
| 9 | 2026-12-03 06:19 | 2026-12-03 06:22 | none | TRIAL-5019: the trace store (Tempo) failed during the trial: Core logged 2 failure line(s) between 06:20:11 and 06:21:02 UTC (tempo incident search failed x2). The trace-derived evidence is missing or partial, so the diagnosis was made on incomplete evidence: an apparatus failure, not an abstention | chunk stopped: TRIAL-5019 was excluded: the trace store (Tempo) failed during the trial: Core logged 2 failure line(s) between 06:20:11 and 06:21:02 UTC (tempo incident search failed x2). The trace-derived evidence is missing or partial, so the diagnosis was made on incomplete evidence: an apparatus failure, not an abstention | code b91f5e1 |
| 10 | 2026-12-03 06:33 | 2026-12-03 06:36 | none | TRIAL-5020: the trace store (Tempo) failed during the trial: Core logged 2 failure line(s) between 06:33:37 and 06:34:05 UTC (tempo incident search failed x2). The trace-derived evidence is missing or partial, so the diagnosis was made on incomplete evidence: an apparatus failure, not an abstention | chunk stopped: TRIAL-5020 was excluded: the trace store (Tempo) failed during the trial: Core logged 2 failure line(s) between 06:33:37 and 06:34:05 UTC (tempo incident search failed x2). The trace-derived evidence is missing or partial, so the diagnosis was made on incomplete evidence: an apparatus failure, not an abstention | code 52d4e91 |
| 11 | 2026-12-03 06:47 | 2026-12-03 06:50 | none | TRIAL-5021: the trace store (Tempo) failed during the trial: Core logged 2 failure line(s) between 06:47:31 and 06:48:13 UTC (tempo incident search failed x2). The trace-derived evidence is missing or partial, so the diagnosis was made on incomplete evidence: an apparatus failure, not an abstention | chunk stopped: TRIAL-5021 was excluded: the trace store (Tempo) failed during the trial: Core logged 2 failure line(s) between 06:47:31 and 06:48:13 UTC (tempo incident search failed x2). The trace-derived evidence is missing or partial, so the diagnosis was made on incomplete evidence: an apparatus failure, not an abstention | code 7e7c9e7 |
| 12 | 2026-12-03 07:01 | 2026-12-03 07:04 | none | TRIAL-5022: the trace store (Tempo) failed during the trial: Core logged 1 failure line(s) between 07:01:36 and 07:01:36 UTC (tempo incident search failed x1). The trace-derived evidence is missing or partial, so the diagnosis was made on incomplete evidence: an apparatus failure, not an abstention | chunk stopped: TRIAL-5022 was excluded: the trace store (Tempo) failed during the trial: Core logged 1 failure line(s) between 07:01:36 and 07:01:36 UTC (tempo incident search failed x1). The trace-derived evidence is missing or partial, so the diagnosis was made on incomplete evidence: an apparatus failure, not an abstention | code 44e3f7d |
| 13 | 2026-12-03 07:15 | 2026-12-03 07:18 | none | TRIAL-5023: the trace store (Tempo) failed during the trial: Core logged 1 failure line(s) between 07:15:35 and 07:15:35 UTC (tempo incident search failed x1). The trace-derived evidence is missing or partial, so the diagnosis was made on incomplete evidence: an apparatus failure, not an abstention | chunk stopped: TRIAL-5023 was excluded: the trace store (Tempo) failed during the trial: Core logged 1 failure line(s) between 07:15:35 and 07:15:35 UTC (tempo incident search failed x1). The trace-derived evidence is missing or partial, so the diagnosis was made on incomplete evidence: an apparatus failure, not an abstention | code 2e3139a |
| 14 | 2026-12-03 07:29 | 2026-12-03 07:32 | none | TRIAL-5024: the trace store (Tempo) failed during the trial: Core logged 1 failure line(s) between 07:29:15 and 07:29:15 UTC (tempo incident search failed x1). The trace-derived evidence is missing or partial, so the diagnosis was made on incomplete evidence: an apparatus failure, not an abstention | chunk stopped: TRIAL-5024 was excluded: the trace store (Tempo) failed during the trial: Core logged 1 failure line(s) between 07:29:15 and 07:29:15 UTC (tempo incident search failed x1). The trace-derived evidence is missing or partial, so the diagnosis was made on incomplete evidence: an apparatus failure, not an abstention | code b09c373 |
