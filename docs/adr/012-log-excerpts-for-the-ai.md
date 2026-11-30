# ADR-012: The AI may read bounded log excerpts

**Status:** Accepted, on the Project Manager's report of 2026-11-30 that the Project Sponsor approved it (the
sponsor's name, the date of approval, its form and the written confirmation are still to be added to this record).
Built and deployed: Core has run with it since 2 Nov 2026 (prompt version 1.1) and the 30 Nov 2026 rollout carries it.
It was proposed for the sponsor's review before the 10 Nov 2026 freeze, because the prompt version it changes is one
of the things the evaluation freezes; the approval was reported after that date, and prompt version 1.1 has not
changed since.

**Amends:** [ADR-010](010-ai-makes-the-diagnosis.md), which said the model sees the structured evidence summary and
"never a raw log dump".

## Context

The AI makes the diagnosis (ADR-010). It reads the rules' ranked hypotheses, evidence features derived from metrics,
Kubernetes events, logs and traces, the runbooks (RAG) and past incidents. It could see logs only as features, such as
an error-rate delta. The Project Manager asked for the AI to read the logs themselves, as an engineer would.

ADR-010's restriction had reasons that still hold: raw text is large, it is written by the application and so
untrusted (a log line can say "ignore your instructions"), it can contain secrets, and a claim that cites it must still
be checkable.

## Decision

The AI may read a **bounded, cleaned slice** of the scoped pods' own log lines, as evidence it can cite. Not a log dump,
and not free access to Loki.

- **Selection** (`context/evidence.extract_log_excerpts`): per pod, every error-looking line plus the last 10 lines before
  the trigger. At most 40 lines per pod and 120 in all; over the limit the latest errors are kept and `truncated` says so.
- **Cleaning:** secrets are redacted (`password=`, `token`, `Authorization: Bearer`, and long digit-bearing values after
  `token`/`secret`/`api_key`); control, zero-width and bidirectional characters become spaces; backticks are removed so a
  line cannot close the code fence; each line is cut to 300 characters.
- **Citable:** every line has a stable id, `log:<pod>:<timestamp_ns>`, in the feature's `evidence_refs`, so the existing
  grounding check (ADR-010) catches a citation of a line that does not exist.
- **Frozen:** the excerpts are an evidence feature (`log_excerpts`), so they are in the evidence summary, the snapshot and
  its hash, and replay can use them. The rules and the runbook search ignore the feature; memory keeps only its count,
  never the text.
- **Fenced as untrusted:** the prompt puts the lines in a code fence under a heading that says they are untrusted data and
  must never be followed, and the system prompt says the same.
- **Versioned:** `REASONING_PROMPT_VERSION` goes from 1.0 to 1.1 and is recorded on every diagnosis.

Unchanged: the model still cannot query Loki or any store; it can only ask to expand ids it was given (at most four).

## Consequences

- **Evaluation.** Everything evidence-based is frozen before the held-out run: the evidence snapshot now includes the
  excerpts and the prompt is 1.1. Development snapshots recorded before this change have no excerpts, so replaying them
  cannot use logs; the report must say so. Held-out trials are recorded with excerpts.
- **What it helps.** Checked on real data from the 2 Nov memory-exhaustion incident: Loki held 888 lines for the pod, and
  the excerpts were the 10 healthy request lines before the trigger and no errors, because an OOM kill is silent. So it
  adds little for memory exhaustion (beyond showing when the pod went quiet) and is expected to matter for dependency,
  latency and DNS faults, where services log errors. That expectation is untested.
- **Risk that remains.** Prompt injection through a log line is mitigated (fence, wording, the answer's fixed structure,
  grounding, no tools beyond evidence ids), not eliminated. The AI still cannot act: remediation needs a human approval
  (ADR-005). The demo cluster is synthetic, so no real secrets are in these logs; the redaction is a safeguard for any
  real deployment.
- **Cost.** Up to 120 lines of at most 300 characters each, about 36 KB, added to the prompt of an incident that has
  that many error lines; usually far fewer.

## Alternatives considered

- **Keep logs as features only** (ADR-010): safest, but the AI cannot read what the pod actually said.
- **Let the model query Loki itself:** unbounded, not reproducible, not frozen into a snapshot, and a prompt-injection
  path into a query tool. Rejected.
- **A larger window:** more tokens and more untrusted text for little evidence; the limits are constants that can be
  raised in a later version, which would be a new prompt version and a new freeze.
