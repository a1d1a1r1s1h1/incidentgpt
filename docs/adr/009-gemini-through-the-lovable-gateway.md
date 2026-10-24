# ADR-009: Gemini Flash through the Lovable AI gateway, as another provider

## Status
Accepted (2026-10-23). The owner asked whether Lovable's Gemini Flash model could replace the local Ollama
model, and approved the design below, including that incident evidence leaves the laptop for Lovable and
Google. Built on branches; nothing in the deployed pipeline changes.

## Context
- The shadow worker (ADR-007) and the replay harness (ADR-006) use a local Ollama model,
  `qwen2.5:7b-instruct`. On this laptop it shares an 8 GB GPU with everything else, and it is slow and fragile:
  a model call took 100 to 155 s on a free GPU, 27 minutes while a game shared it, and minutes after Ollama
  upgraded itself on 2026-10-23 (0.24.0 to 0.40.9). Running it also coincides with fault-free incidents, so
  it must be off for a trial or the demo run.
- The Lovable app already calls Lovable's AI gateway (`ai.gateway.lovable.dev`, OpenAI-compatible) from its
  server code, with a per-project key, `LOVABLE_API_KEY`. Lovable's documentation lists Gemini 3.8 Flash and
  Gemini 3.1 Flash Lite. It gives display names, not API ids, and it does not say the key can be copied or
  used outside the project's own backend, so this design does not try to.

## Decision
Add **`OpenAICompatibleProvider`** (name `lovable-gateway`, default model `google/gemini-3.8-flash`) behind
the existing provider seam, and reach the gateway **through a route in the Lovable app**, `POST /api/reason`,
which holds the key.

- **Laptop to Lovable:** HTTPS with a shared bearer token (`INCIDENTGPT_REASONING_PROXY_TOKEN`, a server secret
  in Lovable and an environment variable here). **Lovable to the gateway:** the project's own key.
- **Selected with** `INCIDENTGPT_LLM_PROVIDER=lovable` for the shadow worker and `--provider lovable` for
  `evaluation replay`. `INCIDENTGPT_LLM_MODEL` / `--lovable-model` pins another Flash model.
- **The route is narrow** because it is a public URL that spends credits: the token is checked first and
  unset means 503, never open; Gemini Flash models only; only `messages`, `tools`, `tool_choice`,
  `max_tokens` and `temperature` are forwarded, bounded, with streaming off; 60 requests a minute per
  instance; request bodies and both secrets are never logged. `GET /api/reason` (with the token) reports the
  pinned model and which Gemini models the gateway lists, so a wrong model id is found before a run.
- **It is still shadow.** Nothing about ADR-007 changes: the model's output is labelled "shadow - not the
  diagnosis" and never writes the diagnosis, the status or the plan. The M2 evidence stays `rules_only`.
- **Failures keep their meaning.** An HTTP error is an `httpx.HTTPError`, so the worker records a
  `reasoning_shadow_failed` event and a replay records an excluded trial that the next run retries. A missing
  token is a `ProviderConfigError`, which is not an HTTP error: it stops a run instead of being recorded as a
  result of every trial.
- **A refusal stops the worker and records nothing.** A 401 or 403 (wrong token), 402 (out of credits) or 429
  (rate limited) is `ProviderRefused`: the next incident would be refused the same way, and two
  `reasoning_shadow_failed` events end an incident's retries for good, so a bad hour in a bulk run would strand
  incidents permanently. `--once` exits with code 4 and says so; the polling worker pauses five minutes.

## Consequences
- **Incident evidence leaves the laptop** for Lovable and Google: the evidence summary, the ranked hypotheses,
  retrieved runbook chunks and whatever the model's evidence lookups return. It is telemetry from a demo
  cluster, with no personal data. Lovable's "AI app context" setting, on by default for Free and Pro
  workspaces, keeps full request and response content for 90 days with secrets stripped; Business and
  Enterprise default to off. Do not point this at a cluster with real data.
- **It spends Lovable AI credits** from the workspace (402 when they run out, 429 when rate limited). Flash is
  cheap; a full replay of the 50 snapshots is on the order of a few hundred requests.
- **The laptop no longer has to run a model.** No GPU or CPU load, so no spurious incidents from it, and it
  works over ordinary HTTPS where the Cloudflare tunnel's port 7844 may be blocked. Whether the worker can
  then run during a live trial is a claim to test in a rehearsal, not to assume.
- **Replays take minutes, not hours.** The ablation rows can be finished without the GPU.
- **Results are for a different model.** Records name `lovable-gateway` and the model id, the resume guard
  refuses to mix them with Ollama's, and they are not comparable with the Ollama rows. They are development
  evidence like those; the table for the thesis is still the Claude run, last, into its own folder.
- **The model id is unverified.** `google/gemini-3.8-flash` is Lovable's display name turned into an id, and
  the docs do not list ids. The first thing to run after publishing is the setup check
  (`scripts/hosted/check-reasoning-proxy.ps1`), which asks the gateway what it has.
- **Tool schemas are adapted.** The engine's strict tool schemas carry `additionalProperties: false`, which
  Gemini's function-schema dialect has historically rejected, so the adapter drops it (the engine validates
  tool input itself). If Gemini still rejects a schema, the setup check's tool test shows it.
- **Rollback is a switch.** Unset `INCIDENTGPT_LLM_PROVIDER` and the worker is back on Ollama; delete the
  Lovable secret and the route returns 503.
