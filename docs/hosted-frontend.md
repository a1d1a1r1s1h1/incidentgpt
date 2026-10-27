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
Restricted gateway   127.0.0.1:8788   (incidentgpt.gateway)     <- 7 read-only routes, token, rate limit
   |  http, Authorization: Bearer <the API's own read token>    <- added here; never leaves this machine
   v
kubectl port-forward 127.0.0.1:8000  ->  IncidentGPT FastAPI (/api/v1)  ->  kind cluster
```

## What is and is not exposed

The tunnel points at the gateway, never at the API. Through the gateway an authenticated caller
can do exactly seven things, all `GET`:

| Route | Takes |
|---|---|
| `/api/v1/status` | nothing |
| `/api/v1/incidents` | `limit` 1-200, `state` active/past/all, `dedupe` true/false |
| `/api/v1/incidents/{uuid}` | nothing |
| `/api/v1/incidents/{uuid}/events` | `after` >= 0, `limit` 1-500 |
| `/api/v1/incidents/{uuid}/metrics` | nothing (the incident's own memory, CPU, throttling, replicas unavailable and restarts over its evidence window; from Prometheus) |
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

The one-command version, which makes ten checks through the tunnel (or against the gateway directly,
with `-Url http://127.0.0.1:8788`) and exits non-zero if any fails:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\hosted\check-tunnel.ps1 -Url https://<random>.trycloudflare.com
```

It checks that a request without a token gets 401 with the gateway's marker header; that the seven
approved GET routes return 200 with the token; and that a POST (405), `/internal/...` and an unlisted
`/api/v1/...` path (both 404) are refused even with it. Three things to know:

- **Run it as the same Windows user that started the gateway.** It reads that user's
  `gateway-token.txt`. A different user, or a sandboxed tool with its own AppData folder, reads a
  different file and sends a token the gateway has never seen.
- **It sends one unauthenticated request and never a wrong token.** After 10 failed authentications
  in 60 s the gateway locks the caller's address out (HTTP 429 with `Retry-After`), so a script, or a
  `curl` loop, that guesses at the token also stops the next real check for about a minute.
- **`HTTP 0` means no response at all**, not a gateway answer. Usually the brand-new tunnel hostname
  has not reached this laptop's DNS server yet (public resolvers see it within seconds); run
  `ipconfig /flushdns` and retry.

The same checks by hand:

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

## After a reboot (or when the app says "backend not connected")

The hosted path is a handful of processes on this laptop, and none of them survives a reboot, a sleep that
breaks the tunnel, or closing the terminal that started them. A quick tunnel also gets a **new address every
run**.

**The quick way:** `.\scripts\hosted\start-stack.ps1 -Hosted` does steps 1 to 4 below (Docker, the port
workaround if it is needed, the hosted path, and it prints the tunnel address); you still do step 5 in Lovable.
Without `-Hosted` it brings up only the local stack (steps 1 and 2) and exposes nothing; add `-Shadow` for the
worker; `-DryRun` shows what it would do. It is safe to run when everything is already up. The steps below are
what it does, for when something fails. In order:

1. **Start Docker Desktop** (it does not start by itself) and wait for `kubectl get nodes` to show three
   `Ready` nodes.
2. **If kubectl says "connection refused"** on `127.0.0.1:<port>` although the nodes are up: Windows has
   reserved the port kind published for the API server (the range changes on every reboot). Run
   `.\scripts\hosted\kind-api-proxy.ps1`. It needs no administrator rights and changes no Windows setting;
   `-Remove` undoes it. Details are in the script's help.
3. **Start the path:** `.\scripts\hosted\run-hosted.ps1` opens the API forward, the gateway and the tunnel in
   three windows of their own. Leave them open.
4. **Read the new address** from the tunnel itself, with no request to the outside:
   `curl.exe http://127.0.0.1:20241/quicktunnel` (`/ready` says whether it is connected).
5. **Put it in Lovable** (Cloud, Secrets, `INCIDENTGPT_API_URL`) and **publish**. The token does not change.
6. **Optional, the shadow worker:** `.\scripts\hosted\run-shadow.ps1` starts the Postgres forward and the
   worker (see [running-locally.md](running-locally.md), "Shadow reasoning"). Stop it before a live trial.

If the app still says "not connected", the tunnel's own counters tell you whether anything arrives:
`curl.exe http://127.0.0.1:20241/metrics | findstr total_requests` stays at 0 until the hosted app reaches it,
which means the address in Lovable is not the live one or it has not been published since.

## Gemini Flash through the Lovable gateway (optional, ADR-009)

The shadow worker and the replay harness can use Lovable's Gemini Flash instead of a local Ollama model: no GPU,
no model to keep running, and it works over ordinary HTTPS. The laptop calls the Lovable app's `/api/reason`
route with a shared token, and that route holds the gateway key. Read [ADR-009](adr/009-gemini-through-the-lovable-gateway.md)
first: **incident evidence leaves the laptop for Lovable and Google**, and each call spends Lovable AI credits.

Set it up once (in your own terminal; do not paste the token anywhere else, or into a chat):

1. Make a token (48 random hex characters from the operating system's cryptographic generator) and keep it on
   the clipboard:

   ```powershell
   $b = New-Object byte[] 24; [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($b); -join ($b | ForEach-Object { '{0:x2}' -f $_ }) | Set-Clipboard
   ```

   (Not `Get-Random`: it is not a cryptographic generator, and over a 36-character set `-Count 40` gives only 36.)

2. In Lovable, add the **server secret** `INCIDENTGPT_REASONING_PROXY_TOKEN` and paste it (the same place as
   `INCIDENTGPT_API_URL`). Not a `VITE_` variable.
3. Merge the frontend pull request that adds `/api/reason` (`feat/reasoning-proxy` in `incident-helper-ai`) and
   **publish**.
4. Put the same token in your terminal's environment. For this window only:
   `$env:INCIDENTGPT_REASONING_PROXY_TOKEN = (Get-Clipboard)`. To keep it for new windows:
   `[Environment]::SetEnvironmentVariable('INCIDENTGPT_REASONING_PROXY_TOKEN', (Get-Clipboard), 'User')`.
5. Check it. This sends only a fixed test prompt, nothing about an incident:

   ```powershell
   .\scripts\hosted\check-reasoning-proxy.ps1
   ```

   All three lines should say PASS. The first lists the Gemini models the gateway really has; if
   `google/gemini-3.8-flash` is not among them, use one that is (`INCIDENTGPT_LLM_MODEL`, or `--lovable-model`).

Then use it:

```powershell
$env:INCIDENTGPT_LLM_PROVIDER = 'lovable'
.\scripts\hosted\shadow-worker.ps1 -Once          # reason about the newest eligible incidents, then exit
```

```bash
.venv/Scripts/python -m evaluation.cli replay full --provider lovable --replay-dir apps/evaluation/replay_trials_lovable
```

**Lighting the past incidents.** The graph's RAG and LLM cards are lit per incident: one the worker has not
reasoned about shows "not wired". To give every converged incident without a result one, newest first (about
200 so far; an incident that already has a result is never redone):

```powershell
$env:INCIDENTGPT_LLM_PROVIDER = 'lovable'
$env:INCIDENTGPT_REASONING_LOOKBACK_MINUTES = '100000'   # about 70 days
$env:INCIDENTGPT_REASONING_BATCH = '250'
.\scripts\hosted\shadow-worker.ps1 -Once
```

Run a handful first (`BATCH` of 5) and look at the time and credits. If the credits run out or the token is
wrong, it stops with exit code 4 and records nothing, so run it again once that is fixed.

A replay needs its own `--replay-dir`: results from another model are refused, not mixed. To go back to Ollama,
clear `INCIDENTGPT_LLM_PROVIDER`; to switch the route off, delete the Lovable secret (it then answers 503).

## AI diagnosis mode (ADR-010)

When Core runs with `INCIDENTGPT_DIAGNOSIS_MODE=ai` and the worker with `-Mode ai` (see
[running-locally.md](running-locally.md) and the demo runbook), the incident API reports the diagnosis the
incident actually has in `effective_diagnosis` (and `diagnosis_state`, `diagnosis_category`, `diagnosis_source`,
`diagnosis_label` on each summary): the AI's, a labelled fallback to the rules, or the rules'. `top_category`
stays the rules' own conclusion. The hosted app shows it once the frontend that reads those fields is
published; until then it keeps showing the rules' diagnosis.

## When something is off

The hosted app shows a state, never demo data:

| What you stop | What the app shows |
|---|---|
| the tunnel (Ctrl-C) or the laptop sleeps | **Backend not connected** (Cloudflare answers 530/502/504) |
| the gateway | Backend not connected |
| the port-forward / Docker | Backend not connected (the gateway answers 502) |
| a wrong or rotated gateway token | "rejected the service credentials" |
| ten wrong tokens inside a minute from one address | HTTP 429 (`Retry-After`) for that address until the window passes; the hosted app comes from other addresses and is not affected |
| a signed-in user not on the allowlist | "Not an authorized operator" |

## Hardening for anything longer-lived than a demo

A quick tunnel's random URL and the bearer token are enough for a short demo. For more: a **named
tunnel** (stable hostname, needs a Cloudflare account and a domain) behind **Cloudflare Access** with a
service token, so unauthenticated requests are stopped at Cloudflare before they reach this laptop;
rotate the gateway token (`-RotateToken`); and replace the dev API token committed in the manifest
with a Kubernetes Secret.

### A stable address: a named tunnel

A quick tunnel's `trycloudflare.com` address changes on every start and cannot be reserved, which is why the
Lovable secret has to be updated after every reboot. A named tunnel keeps one hostname. It needs a Cloudflare
account and **a domain whose DNS is on Cloudflare**; without one it is not possible. This is Cloudflare's
documented flow ([connect-apps](https://developers.cloudflare.com/cloudflare-one/connections/connect-apps));
it has not been run against your account, because it needs your login. Replace `<your-domain>`:

1. `cloudflared tunnel login` opens a browser; pick the domain. It writes `cert.pem` into
   `%USERPROFILE%\.cloudflared\` (private, never commit it).
2. `cloudflared tunnel create incidentgpt-gateway` prints a tunnel id and writes `<tunnel id>.json` (the tunnel's
   credentials, also a secret) next to it.
3. `cloudflared tunnel route dns incidentgpt-gateway incidentgpt-api.<your-domain>`
4. Create `%USERPROFILE%\.cloudflared\config.yml`. **The service must be the gateway (8788), never the API
   (8000)**; `start-tunnel.ps1` checks this for you, and `tunnel run` does not:

   ```yaml
   tunnel: <tunnel id>
   credentials-file: C:\Users\<you>\.cloudflared\<tunnel id>.json
   ingress:
     - hostname: incidentgpt-api.<your-domain>
       service: http://127.0.0.1:8788
     - service: http_status:404
   ```

5. Check that 8788 is the gateway (`curl.exe -s -o NUL -w "%{http_code}" http://127.0.0.1:8788/api/v1/status`
   must print `401`), then `cloudflared tunnel run incidentgpt-gateway`. Set `INCIDENTGPT_API_URL` in Lovable to
   `https://incidentgpt-api.<your-domain>` **once**; it stays the same across reboots. `run-hosted.ps1` still
   starts the quick tunnel; for a named one, start the API forward and the gateway with `start-backend.ps1` and
   `start-gateway.ps1` and run the line above instead.
6. **Cloudflare Access in front is a separate step, and not free of work.** Access (Zero Trust, a self-hosted
   application on the hostname, a Service Auth policy) stops unauthenticated requests at Cloudflare. The Lovable
   server function would then have to send two headers, `CF-Access-Client-Id` and `CF-Access-Client-Secret`, from
   a service token: a small change to the frontend's server client (`src/lib/incidentgpt/client.server.ts`) plus
   two new Lovable secrets. **That change does not exist yet**, so until it does, Access would block the app.
   Skip this step and rely on the gateway's token and lockout, as the quick tunnel does today. It is required
   before any write path is exposed ([ADR-008](adr/008-hosted-approve-from-the-frontend.md)).
