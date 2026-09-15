# TDD evidence: the operations console redesign

## Source

The user's own detailed spec: a premium, dark, glassmorphism operations
console for the home page (`/`) -- hero + status badge, a 6-card KPI
strip, live CPU/memory/network trend charts, active incidents,
services grid, a stability banner, a recent-activity timeline, and
quick tools. No `*.plan.md`.

Test runner: `.venv/Scripts/python.exe -m pytest`.

## What was already there vs. what is new

Most of the spec's data was already live and tested from earlier
phases (system state, per-service health, active incidents, pods,
Chaos Mesh/Grafana links). What this cycle actually added, with tests:

- `triage.namespace_utilization()` / `average_response_seconds()` /
  `restarting_pods_count()` -- pure aggregation over data already
  fetched elsewhere, no new queries.
- `triage.network_bandwidth_bps()` / `network_bandwidth_trend()` /
  `namespace_utilization_trend()` -- three genuinely new Prometheus
  queries (network had never been queried anywhere in this project).
- `detector.repository.list_recent_activity()` + `triage.format_activity()`
  -- a new activity feed blending `incident_events` with
  `k8s_resource_events`.
- The entire home-page HTML/CSS -- a new dark-glass stylesheet
  (`_DASH_STYLE`) and a full rewrite of `home()` and its rendering
  helpers, replacing the previous plain light/dark table theme for
  this one page only (`/ui` and `/ui/incidents/{id}` are unchanged).

## RED / GREEN

| Function(s) | RED | GREEN |
|---|---|---|
| `namespace_utilization`, `average_response_seconds`, `restarting_pods_count`, `network_bandwidth_bps/trend` | 13 failed (`AttributeError`) | 13 passed |
| `format_activity` | 4 failed | 4 passed |
| `namespace_utilization_trend` | 2 failed | 2 passed |
| HTML/CSS rendering | not unit-testable (server-rendered markup); see Live verification | -- |

One self-inflicted RED that was a test bug, not a defect:
`test_namespace_utilization_averages_application_services_only` and
`test_average_response_seconds_excludes_infrastructure_services`
asserted exact float equality (`== 0.30`) against a computed average,
which fails on ordinary floating-point representation
(`0.30000000000000004`). Fixed with `pytest.approx`.

## Defects this cycle exposed

**A live-data reconnect storm, found testing `list_recent_activity`
live rather than only against fixtures.** The first version unioned
every `k8s_resource_events` row for Deployments and ReplicaSets in the
namespace. Run against the real database, the feed was one
namespace resync away from being useless: this session's own Docker
restart made the Watcher's Kubernetes watch reconnect, and a
reconnecting watch re-observes every object's current state as if it
had just changed. That produced dozens of same-second rows reporting
"deployment change" for objects whose spec had not actually moved,
burying every real, days-apart incident under noise from the last few
minutes. Fixed with a `LAG()` window function comparing each
Deployment's image list to its own immediately-previous recorded
state -- a row is only surfaced when something actually differs.
Verified against 6 days of real history before and after: the fix
produces a clean, sparse, correctly-dated feed; the unfixed version
produced 10 identically-timestamped rows in the first page alone.

## Live verification

Every number on the rendered page, read directly from the deployed
console rather than a fixture, immediately after rebuilding and rolling
out the image and reconfirming the running pod was serving the new code:

```
status badge:            STABLE        (state HEALTHY, display-mapped)
status message:          "All monitored services are healthy."
stability banner:        "System stable — no active incidents detected."
active incidents:        0  -> "No active incidents — all monitored
                                services are stable."
KPI strip:               3/3 healthy services, 6% CPU, 61% memory,
                          12.0 KB/s network, 0 active alerts
monitoring trend charts: CPU 5.7%, memory 61.2%, network 12.0 KB/s
                          -- each a populated, non-flat sparkline
facts row:                4/4 ready pods, 3/3 healthy nodes,
                          4 pods with restarts, 95ms avg response
services grid:            checkout/inventory/payment/loadgen, each with
                          real requests/errors/p95/cpu/memory and a
                          populated per-service trend chart; loadgen
                          correctly labelled "(test load)"
pods table:               4 real pods, real node, real age (5d)
recent activity:          12 real entries spanning 2026-09-10 to
                          2026-09-15, correctly interleaving "Incident
                          detected" and "Deployment change", newest first
quick tools:              Grafana, Chaos Mesh, All incidents, API docs,
                          Investigation workspace -- all 5 present
```

Confirmed visually via a real browser render (not just the HTML/text):
hero gradient title, live pulse dot, glass cards with blur and border
glow, gradient-filled area charts, and hover-lift transitions all
render as designed. The one section furthest down the page (Quick
Tools) intermittently failed to *screenshot* in the automated browser
tool -- confirmed via direct DOM/CSSOM inspection
(`getBoundingClientRect`, `getComputedStyle`) to be correctly
positioned inside the viewport with the right background, blur and
border the whole time, so this was a browser-pane screenshot-capture
limitation at that scroll depth, not a rendering defect in the page.

Every historical page swept without error: `/`, `/ui`, `/health` all
return 200 after the rebuild.

## Coverage

`pytest --cov=incidentgpt.triage`: 94% before this cycle, unaffected
in kind by this addition -- every new function has a direct test, and
the new HTML rendering in `api/ui.py` is (as before) exercised by the
live render above rather than by unit tests, matching this project's
established convention for this specific file: "No E2E browser test.
The page is server-rendered with no client-side behaviour, so its
logic is covered by unit tests and its output by the live render."

## Known gaps / deliberate simplifications

- **"Restarting pods" means "pods with a nonzero restart count"**, not
  "currently in a restart loop right now" -- the same pods have had
  occasional restarts over 5+ days of uptime and are stable now. This
  is the standard, honest reading of that KPI (a pod's cumulative
  restart count, which is all Kubernetes exposes cheaply), not a claim
  that anything is actively flapping.
- **"Remediation proposed" (an example activity type in the original
  spec) is not one of the emitted labels.** No event is ever logged
  when a plan first becomes available (it is recomputed on every read,
  not written to `incident_events`), so labelling one would mean
  inventing an event that was never recorded. `approved`/`rejected`/
  `remediation_executed`/`verified` are used instead, since those are
  real, logged actions.
- **`reasoning_confidence` still reads "n/a (LLM reasoning not
  enabled)"** on every incident card -- the live pipeline still does
  not call the Reasoning Engine automatically (a separate, explicit
  decision from wiring up `OllamaProvider` for evaluation/replay use
  earlier this session). Showing a number here would mean inventing one.
