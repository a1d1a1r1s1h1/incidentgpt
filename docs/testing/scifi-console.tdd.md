# TDD evidence: sci-fi console, login gate and shared theme

## Source

The user's request: "update the UI and make a login screen, remove the
white border and give it a complete sci-fi overhaul across all screens".
No `*.plan.md`. Classified as a bounded change (every screen already
existed); the design was presented in chat and approved before any code.

Test runner: `.venv/Scripts/python.exe -m pytest`. Suite: 447 -> 548
(101 new tests, all pure -- no cluster needed).

## What was there vs. what is new

- **The white border.** Root cause: the home page never reset the
  browser's default 8px `<body>` margin and never gave `<body>` a
  background, so its dark panel floated inside a light frame.
- **Three stylesheets.** A light/dark-adaptive one for the incident list
  and detail pages (white in a light-mode browser), a dark glass one for
  home, and the workspace's own colours. Now one: `api/theme.py`. The old
  class and CSS-variable names are kept (the legacy `--bg/--card/...` and
  the dashboard's `--d-*` are aliases of the new tokens), so `ui.py`'s
  markup did not change to be re-skinned; it shrank by ~400 lines of CSS.
- **No login existed**, in front of a console whose Approve button
  executes real actions against the cluster. Now: `api/auth.py` (pure
  logic), `api/login.py` (routes + gate), mounted by one `login.install(app)`
  line in `app.py`.

## RED / GREEN

| Module | Tests | RED | GREEN |
|---|---|---|---|
| `auth.py` -- fail-closed config, constant-time credential check, signed expiring sessions, tamper/garbage rejection, open-redirect-safe `next` | 40 | collection error (module missing) | 40 passed |
| `login.py` -- the gate, exemptions, login/logout, cookie flags, generic failure message, failure delay, unconfigured behaviour | 29 | collection error | 29 passed |
| `theme.py` -- no white frame, no light mode, every used CSS variable defined, no external fetches, reduced-motion, WCAG AA text contrast, HUD/shell, escaped login page | 32 | 1 failed (`ui._page` not yet on the theme); the other 31 pass against the new module | 32 passed |

Lint: the new files are clean under the repo's ruff config. (`app.py` and
`ui.py` each had one import-order warning before this change; untouched.)

## Decisions worth keeping

- **What stays open without a session:** `/health` and `/internal/*`
  (the Watcher, the Alertmanager webhook receiver and the evaluation
  harness call them and cannot sign in), plus `/login` and `/logout`.
  Everything else -- including the approve/reject/verify forms and `/docs`
  -- is gated.
- **Fail-closed.** No credential defaults in code; with any of the three
  settings missing, no login succeeds and the sign-in screen says so. The
  local manifest supplies dev-only values, like the Postgres dev password.
- **No external fonts or CDNs**, so the console renders offline in a demo
  room. Text colours are tested against WCAG AA because the charter audits
  the approval interface in Sprint 5.

## What the unit tests do not cover

- **The real app's wiring.** `app.py` loads a kubeconfig at import, so
  the gate tests run on a stand-in app that calls the same
  `login.install()`. The real wiring is verified live (below).
- **How it looks.** Server-rendered HTML can't be unit-tested for looks.

## Live verification (15 Oct 2026, local kind cluster)

New image built and loaded, pod restarted, then checked from outside:

| Check | Result |
|---|---|
| New code actually running in the pod (theme CSS present, login configured, gate installed) | yes |
| `GET /` and `GET /ui` without a session | 303 -> `/login?next=...` |
| `GET /login` | 200 |
| Wrong password | 401, no cookie |
| Right password | 303 -> `/`, session cookie set |
| `POST /internal/incidents/{id}/snapshot` with no session (nonexistent id) | 404 -- the route was reached, not redirected |
| **Demo path under the gate:** inject the memory fault; Watcher opens an incident with no browser session | incidents 148 -> 149 within ~10 s |
| All screens rendered with a live session and inspected at 1280-1440px (headless Edge): login, home, incident list, incident detail, investigation workspace | no white frame on any |

## Not done / known limits

- One shared operator account over a plain-HTTP port-forward: no
  per-person audit trail, no rate limiting beyond a short delay on a
  failed attempt, no CSRF token (the session cookie is `SameSite=Lax`).
  This is the starting point for the Sprint 5 security review, not its
  conclusion.
- The approve/reject forms still ask for a free-text "actor" name rather
  than taking it from the session. A natural follow-up.

## Rollback

Code: `git revert` the commit. Running image: the previous image is tagged
`incidentgpt/core:pre-scifi`:

```bash
docker tag incidentgpt/core:pre-scifi incidentgpt/core:local
kind load docker-image incidentgpt/core:local --name incidentgpt
kubectl -n incidentgpt rollout restart deploy/incidentgpt-core
```
