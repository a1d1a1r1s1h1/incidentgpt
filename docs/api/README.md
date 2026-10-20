# IncidentGPT JSON API (`/api/v1`)

A read-only JSON view of IncidentGPT's incidents, for the React frontend's
**server** (a backend-for-frontend). It is not a browser API: there is no
CORS and no cookie, and the frontend's browser code never sees the token.

The machine-readable contract is [`openapi.json`](openapi.json). It is
committed, and `test_openapi_contract.py` fails whenever it and the code
disagree. Regenerate with `python scripts/export_openapi.py` (or check it in
CI with `--check`).

## Authentication

`Authorization: Bearer <token>`, where tokens come from the
`INCIDENTGPT_API_TOKENS` environment variable of the core service:
comma-separated `scope:token` pairs, e.g. `read:<48 hex chars>`.

| Scope | Allows |
|---|---|
| `read` | every endpoint below |
| `approve` | reserved for the remediation endpoints (not built); also satisfies `read` |

- **Fail-closed.** With no valid token configured, every request is `503`.
  A token under 32 characters, an unknown scope, or one token under two
  scopes is ignored (with a warning), never guessed at. Two tokens for one
  scope are fine, so a token can be rotated without downtime.
- A missing, malformed or wrong token is `401` with one generic message; a
  valid token for the wrong scope is `403`.
- `X-IncidentGPT-Actor: <who>` may say which human the server acts for. It is
  recorded for audit only and is **never verified or trusted**: nothing
  authorizes on it. Verified identity is a later requirement of the
  remediation endpoints.
- Responses carry `Cache-Control: no-store`.
- The cookie login that protects the HTML console does **not** apply here
  (the caller is a server, not a browser); the router enforces the token
  itself, and a test walks every route to prove no route skips it.

## Endpoints

| Operation | Request | Returns |
|---|---|---|
| `get_status` | `GET /api/v1/status` | service, api version, time, `database: ok \| unavailable` |
| `list_incidents` | `GET /api/v1/incidents?limit=50&state=all&dedupe=true` | `items` (summaries), `counts {active, past}`, `as_of`, `active_window_minutes` |
| `get_incident` | `GET /api/v1/incidents/{incident_id}` | summary, scope, correlation (ranked hypotheses + signals), evidence features with sources, plain-language narrative, snapshot id and hash |
| `list_incident_events` | `GET /api/v1/incidents/{incident_id}/events?after=0&limit=200` | the audit timeline, oldest first, plus `next_after` |

`limit` is 1-200 (events 1-500). `state` is `active`, `past` or `all`.

## Semantics worth knowing

- **`state` is `active` or `past`, never "resolved".** An incident is active
  for 30 minutes after detection unless it reaches a terminal status. One that
  merely got old is `past` with `aged_out: true`: nothing in the pipeline has
  verified it was fixed, so the API does not claim it was. In practice most
  incidents stay `status: "open"` forever.
- **De-duplication matches the console.** One fault raises several signals
  (an OOM is both a memory and a crash-loop signal); by default they collapse
  to one incident, represented by the strongest signal, with `signal_count`.
  `dedupe=false` returns raw signals. `counts` cover everything found in the
  window read (before the `state` filter and `limit`).
- **Abstention is its own state.** `decision: "no_diagnosis"` /
  `abstained: true` means the evidence was too weak to name a cause; the
  closest category is in `correlation.hypotheses`, not in `top_category`.
- **`diagnosis` (the LLM's) is `null`.** The live pipeline is rules-only; the
  reasoning engine is not wired into it.
- **Open vs typed fields.** Scope, hypotheses, evidence features and the
  snapshot are typed. A feature's `detail`, `evidence_pointers` and an event
  `payload` are deliberately open objects: the pipeline may add keys.
- **`pipeline_stage`, the narrative and de-duplication are computed by the
  console's own functions** (`triage.py`, `narrative.py`), so the HTML console
  and this API cannot disagree about an incident.

## Not here yet

Remediation (approve, reject, verify) is intentionally not part of this API.
It will arrive behind the `approve` scope, with the human's own signed token
verified by the backend and an approval bound to the exact plan that was
shown. Nothing in `/api/v1` can reach the Kubernetes API.

## Try it

```bash
TOKEN=...   # the read token from the core deployment's INCIDENTGPT_API_TOKENS
curl -s -H "Authorization: Bearer $TOKEN" http://localhost:8000/api/v1/status
curl -s -H "Authorization: Bearer $TOKEN" "http://localhost:8000/api/v1/incidents?limit=5"
```
