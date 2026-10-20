# Connecting the hosted frontend to the backend on this laptop

The frontend (Lovable Cloud) runs on the internet. The backend runs on this laptop in a kind
cluster. This is how the two are joined without putting the backend on the internet.

```
Browser (Lovable-hosted app)
   |  (signed in with Supabase; operator allowlist checked on the server)
   v
TanStack Start server function (Lovable's Cloudflare Worker)   <- holds the gateway token, server-side only
   |  HTTPS, Authorization: Bearer <gateway token>
   v
Cloudflare Tunnel (public https://...trycloudflare.com)         <- exposes ONLY the gateway
   v
Restricted gateway   127.0.0.1:8788   (incidentgpt.gateway)     <- 6 read-only routes, token, rate limit
   |  http, Authorization: Bearer <the API's own read token>    <- added here; never leaves this machine
   v
kubectl port-forward 127.0.0.1:8000  ->  IncidentGPT FastAPI (/api/v1)  ->  kind cluster
```

## What is and is not exposed

The tunnel points at the gateway, never at the API. Through the gateway an authenticated caller
can do exactly six things, all `GET`:

| Route | Takes |
|---|---|
| `/api/v1/status` | nothing |
| `/api/v1/incidents` | `limit` 1-200, `state` active/past/all, `dedupe` true/false |
| `/api/v1/incidents/{uuid}` | nothing |
| `/api/v1/incidents/{uuid}/events` | `after` >= 0, `limit` 1-500 |
| `/api/v1/infrastructure` | nothing (nodes, cluster health, topology; from Prometheus) |
| `/api/v1/metrics/resources` | `minutes` 1-180 (per-node CPU and memory, network; from Prometheus) |

Everything else is blocked: `/internal/*` (404), the console `/ui`, `/docs`, `/openapi.json`,
login, health, every write (405) and every other path (404). Without a valid token **every**
path is a plain 401, so a stranger cannot learn which routes exist.

Other properties (all tested in `apps/core/incidentgpt/tests/test_gateway.py`):

- two different tokens: the **gateway token** (what the hosted app sends) and the API's own **read
  token** (added by the gateway, never leaves this machine). A leaked tunnel token is not the API's;
- the query string forwarded to the API is rebuilt from validated values, never copied;
- the API's error text, redirects, non-JSON and oversized bodies are never passed on;
- per-client rate limit and lockout after repeated bad tokens;
- binds `127.0.0.1` only (refuses anything else); refuses to start without a token;
- the API's `/internal/*` routes are unauthenticated by design (cluster-internal): they are
  reachable only on this machine, never through the gateway.

A quick tunnel is **public**: anyone can reach the URL, and the bearer token is what stops them.

## Run it (three terminals, Windows PowerShell)

```powershell
cd Z:\incidentgpt-workspace\incidentgpt
```

1. The API on localhost (leave open):

```powershell
.\scripts\hosted\start-backend.ps1
```

2. The gateway (leave open). The first time, show the token once to copy it into Lovable:

```powershell
.\scripts\hosted\start-gateway.ps1 -ShowToken
```

Later runs: `.\scripts\hosted\start-gateway.ps1`. The token lives in
`%LOCALAPPDATA%\IncidentGPT\gateway-token.txt`, outside the repo. `-RotateToken` makes a new one.

3. The tunnel (leave open). **This makes the gateway public.** It refuses to start unless the port is
the gateway and rejects unauthenticated requests:

```powershell
.\scripts\hosted\start-tunnel.ps1
```

It prints `https://<random>.trycloudflare.com`. That URL changes each run.

Each script has `-DryRun` to run its checks without starting anything.

## Configure Lovable (server secrets, not the browser)

In the Lovable project: **Cloud -> Secrets** (server-side environment). Set exactly these three:

| Secret | Value |
|---|---|
| `INCIDENTGPT_API_URL` | the tunnel URL, e.g. `https://<random>.trycloudflare.com` (no trailing path) |
| `INCIDENTGPT_API_TOKEN` | the **gateway** token from `-ShowToken` |
| `INCIDENTGPT_OPERATOR_EMAILS` | the verified sign-in email(s) allowed to see incidents, comma-separated |

Never create a `VITE_` variable for any of these: `VITE_` values are baked into the browser bundle
(a guard test in the frontend repo fails if one appears). Do **not** set `VITE_INCIDENTGPT_FIXTURES`
for live testing: demo data must stay off.

Lovable's preview picks up the connected branch's latest commit automatically. A new secret value
is read by the server on its next start; if the app still shows "not configured", re-run the
preview or republish.

## Check it

```powershell
$token = (Get-Content "$env:LOCALAPPDATA\IncidentGPT\gateway-token.txt" -Raw).Trim()
$url = 'https://<random>.trycloudflare.com'
# 401: closed to anyone without the token
try { Invoke-WebRequest "$url/api/v1/incidents" -UseBasicParsing } catch { $_.Exception.Response.StatusCode.value__ }
# 200: open with it
(Invoke-RestMethod "$url/api/v1/status" -Headers @{ Authorization = "Bearer $token" })
# 404: the internal routes are not reachable even with it
try { Invoke-WebRequest "$url/internal/snapshot/x" -Headers @{ Authorization = "Bearer $token" } -UseBasicParsing } catch { $_.Exception.Response.StatusCode.value__ }
```

## When something is off

The hosted app shows a state, never demo data:

| What you stop | What the app shows |
|---|---|
| the tunnel (Ctrl-C) or the laptop sleeps | **Backend not connected** (Cloudflare answers 530/502/504) |
| the gateway | Backend not connected |
| the port-forward / Docker | Backend not connected (the gateway answers 502) |
| a wrong or rotated gateway token | "rejected the service credentials" |
| a signed-in user not on the allowlist | "Not an authorized operator" |

## Hardening for anything longer-lived than a demo

A quick tunnel's random URL and the bearer token are enough for a short demo. For more: a **named
tunnel** (stable hostname, needs a Cloudflare account and a domain) behind **Cloudflare Access** with a
service token, so unauthenticated requests are stopped at Cloudflare before they reach this laptop;
rotate the gateway token (`-RotateToken`); and replace the dev API token committed in the manifest
with a Kubernetes Secret.
