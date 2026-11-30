"""The held-out campaign's chunk runner (docs/experiments/heldout-campaign.md).

One chunk is about an hour: a preflight, the next few trials of the pre-registered sequence, and a checkpoint.
`plan` holds the sequence and the ledger header it is guarded by; `preflight` the checks before a trial;
`checkpoint` what is saved after; `chunk` the loop that ties them together.
"""
