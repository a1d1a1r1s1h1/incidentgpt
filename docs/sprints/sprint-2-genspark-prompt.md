# Genspark prompt: Sprint 2 progress demo deck

Paste everything inside the box into Genspark AI Slides. Before you do, capture the screenshots listed at the bottom of this file. Genspark can't see your screen, so the deck has labelled image placeholders for you to drop them into.

Numbers worth checking before you present (they are not on the Trello cards, so I derived them):
- **Story points** are my estimates on the same scale as your Sprint 1 report (Fibonacci, 1 pt ≈ half a day). Change them if you'd rather use different values.
- **447 tests / 89 commits** come from the repo today.

---

```
Create a 13-slide progress-demo deck for a university capstone, "Sprint 2 Project Progress Demo". It continues an earlier Sprint 1 deck, so keep the same structure: sprint goal, backlog table, completed work, backend progress, frontend progress, agile tooling, retrospective, next sprint.

AUDIENCE: course instructor and TA (Clark University, Fall 2026), technical but time-pressed.
TONE: plain, precise, confident. No marketing language. No emoji. Short sentences.
LENGTH: 13 slides, about 10 minutes plus a 5-minute live demo.
LOOK: dark navy background, one teal accent, white text, large numerals for key figures, generous spacing, one idea per slide. Use simple diagrams, not clip art. Title font large and sans-serif.
RULES: Use ONLY the facts below. Do not invent metrics, names, dates, quotes, logos or screenshots. Where I write [IMAGE: ...], insert a clearly labelled empty image frame with that caption and nothing else. Add concise speaker notes to every slide (2-4 sentences, spoken style).

PROJECT: IncidentGPT — AI-Assisted Kubernetes Incident Diagnosis and Bounded Remediation.
TEAM: Adarsh Kumar (Project Manager and Lead Engineer), Akanksha Gawarepatil (Evaluation and Knowledge Engineer).
DATE OF THIS DEMO: 15 October 2026.

SLIDE 1 — Title
"IncidentGPT" / "Sprint 2 Project Progress Demo" / "AI-Assisted Kubernetes Incident Diagnosis and Bounded Remediation" / team names and roles / "Clark University, Fall 2026 · 15 October 2026".

SLIDE 2 — Where we are
Left column "Sprint 1 · 1–16 Sep · done": governance and charter approved, requirements and evaluation design signed off, local 3-node Kubernetes cluster with a 3-service demo app, five-category failure taxonomy. Big number: "28 / 31 points".
Right column "Sprint 2 · 17 Sep – 15 Oct · this demo": the system now notices a fault by itself and freezes the evidence. Big number: "44 / 44 points".
Footer: "Build order is deliberately bottom-up and AI-last: no AI in the pipeline until the evidence layer is proven."

SLIDE 3 — Sprint 2 goal and ways of working
Goal (quote exactly): "The instrumented environment is operational, and the system can notice a fault on its own: telemetry backends and alert rules, a watcher that records cluster events, an incident detector that opens and de-duplicates incidents, a topology graph that scopes them, and an evidence builder that freezes a tamper-evident snapshot. No AI yet."
Four small facts: "Dates: 17 Sep – 15 Oct 2026" · "Tracker: Trello, one list per sprint" · "Estimation: Fibonacci points, 1 pt ≈ half a day" · "Definition of Done: committed to main, unit tests pass, documented, card checklist complete, reviewed by the other team member".

SLIDE 4 — Sprint 2 backlog (table)
Columns: Task | User story | Owner | Pts | Status. Every Status is "Done".
Task 6 | As an engineer, I want metrics, logs and traces backends with dashboards and alert rules, so every service is observable. | Adarsh | 5
Task 7 | As the system, I want a watcher that records pod, event, deployment and ReplicaSet changes and dispatches triggers, so cluster-reported failures are never lost. | Adarsh | 8
Task 8 | As the evaluator, I want a ground-truth label schema and provenance record, so every trial's expected diagnosis is fixed before it runs. | Akanksha | 5
Task 9 | As an on-call engineer, I want incidents opened, fingerprinted and de-duplicated, so one fault is one incident. | Adarsh | 8
Task 10 | As an on-call engineer, I want each incident scoped using the infrastructure topology and the service dependency graph, so I see what is affected. | Adarsh | 5
Task 12 | As an analyst, I want evidence gathered per incident and frozen with a content hash, so a diagnosis can always be checked against exactly what was seen. | Adarsh | 13
Total row: 44 points, all delivered. Below the table: "Milestone M1 — instrumented environment operational (18 Sep): met."

SLIDE 5 — How the pieces fit (diagram)
A left-to-right flow of six boxes with arrows: "Prometheus · Loki · Tempo · Grafana (Task 6)" -> "Watcher + Postgres event store (Task 7)" -> "Incident Detector: fingerprint + de-duplicate (Task 9)" -> "Topology + dependency graph: scope (Task 10)" -> "Context Builder: metrics, logs, traces, k8s events (Task 12)" -> "Frozen evidence snapshot, SHA-256 hash (Task 12)". Caption: "Everything on this slide runs today, with no AI component."

SLIDE 6 — Backend progress
Three image frames in a row:
[IMAGE: Grafana dashboard for the demo services showing metrics]
[IMAGE: terminal showing incidents and incident_events rows in Postgres]
[IMAGE: terminal showing the test suite: 447 passed]
Beneath, three one-line captions: "Observability stack: metrics, logs, traces" / "Incidents and their event timeline stored in Postgres" / "447 unit tests passing".

SLIDE 7 — Live demo: the one feature
Title: "Demo: a fault happens, and the system notices and freezes the evidence".
Numbered steps, each one line:
1. Healthy system: all services green.
2. Inject a memory fault into the payment service (Chaos Mesh).
3. The kernel OOM-kills the container.
4. The watcher sees it; an incident opens within seconds.
5. The incident is scoped: payment, and checkout upstream of it.
6. Evidence is gathered: metrics, logs, traces, Kubernetes events.
7. The evidence is frozen and a content hash is returned.
Footer: "Nothing in IncidentGPT is told that a fault was injected."

SLIDE 8 — Demo evidence (fallback)
Four image frames in a 2x2 grid:
[IMAGE: Chaos Mesh experiment applied]
[IMAGE: kubectl showing payment OOMKilled and restarting]
[IMAGE: the incident open in the console, with its evidence table]
[IMAGE: the snapshot response showing evidence_snapshot_id and snapshot_hash]

SLIDE 9 — Frontend progress
Two large image frames side by side:
[IMAGE: console home page showing system health and the active incident]
[IMAGE: incident detail page with the evidence table and timeline]
Caption: "Triage console: one place to see health, active incidents and their evidence."

SLIDE 10 — Numbers
Four large figures with small labels: "447" unit tests passing · "89" commits on main · "6 of 6" Sprint 2 stories done · "1" milestone met (M1).
Footnote: "Repository is private, per the charter. Instructor and TA collaborator access pending GitHub usernames."

SLIDE 11 — Agile tooling
Left: [IMAGE: Trello board showing the sprint lists: Done (Sprint 1), Done (Sprint 2), Sprint 3 To Do, Doing, In Review, Sprint 4/5/6 Planned, Blocked].
Right, short bullets: "One list per sprint, all 31 charter tasks assigned to a sprint" · "Every card: user story, checklist, owner, start date" · "Board shared with instructor and TA" · "Sprint 1 and Sprint 2 cards complete".

SLIDE 12 — Retrospective and carry-over
Three columns.
Went well: "Bottom-up order paid off: each stage was tested before the next was built on it." / "Running a real injected fault through the pipeline exposed problems unit tests did not."
To improve: "CI was planned in Sprint 1 and has slipped twice. It becomes the first task of Sprint 3." / "The Sprint 1 action for the second team member's work to land through her own commits and pull requests is still open."
Carried over: "GitHub Actions CI workflow (Task 3)" · "Practitioner review of the failure taxonomy".

SLIDE 13 — Next: Sprint 3 and the roadmap
Top: "Sprint 3 · 16–28 Oct · goal: first end-to-end pipeline with no AI (Milestone M2, 28 Oct)". Four items: "Task 11 Runbook corpus (Akanksha)" · "Task 13 Deterministic correlation rules" · "Task 14 First chaos experiment" · "Task 15 Evaluation harness and scoring".
Bottom: a horizontal timeline with six sprint blocks and five diamonds: Sprint 1 (1–16 Sep) and Sprint 2 (17 Sep–15 Oct) filled in as complete; Sprint 3 (16–28 Oct, M2 28 Oct); Sprint 4 (29 Oct–18 Nov, M3 18 Nov); Sprint 5 (19 Nov–2 Dec, M4 2 Dec); Sprint 6 (3–11 Dec, M5 11 Dec: final submission and defence). Label M1 at 18 Sep.
Closing line: "Questions?"
```

---

## Screenshots to capture before you build the deck

1. Grafana dashboard for the demo services (`localhost:3000`).
2. Postgres rows: run `kubectl -n incidentgpt exec deploy/postgres -- psql -U incidentgpt -c "select incident_id, status, detected_at, evidence_snapshot_id from incidents order by detected_at desc limit 5;"` and screenshot the output.
3. Test suite: `.venv/Scripts/python.exe -m pytest -q`, showing `447 passed`.
4. Chaos Mesh experiment applied (`localhost:2333`, or the `kubectl apply` output).
5. `kubectl -n demo get pods -w` showing `payment` going `OOMKilled` and restarting.
6. Console home with the active incident (`localhost:8000`).
7. Incident detail page: evidence table and timeline.
8. The snapshot `curl` response with `evidence_snapshot_id` and `snapshot_hash`.
9. Trello board (all lists visible).

Take 4–8 during the rehearsal run, which also gives you the recorded fallback.
