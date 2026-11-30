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

## Chunks

| Chunk | Start | End | Trials (id: cell, outcome) | Excluded (id: reason) | Host events | Commit |
|---|---|---|---|---|---|---|
