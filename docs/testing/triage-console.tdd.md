# TDD evidence: SRE triage console

## Source

No `*.plan.md`. Journeys were derived from the request that opened this
cycle: refine the existing home page into a live SRE triage console
without rebuilding it, keeping the dark visual style and service-card
layout while changing the information hierarchy.

Test runner: `.venv/Scripts/python.exe -m pytest` (Python project; the
skill's npm defaults do not apply).

## User journeys

1. As an SRE, I see overall state (HEALTHY / DEGRADED / CRITICAL) at a
   glance, so I know whether to act.
2. As an SRE, infrastructure-only alerts never mark the system
   unhealthy, so `InfoInhibitor` does not mislead me.
3. As an SRE, each service's state reflects its own alerts and
   telemetry, so the console tells me *where*, not only *that*.
4. As an SRE, `loadgen` is shown as test infrastructure, so the healthy
   count means how much of the application works.
5. As an SRE, Active Incidents show pipeline stage, probable cause,
   confidence, evidence and remediation.
6. As an SRE, repeated signals for one underlying incident appear once.
7. As an SRE, the Pods section shows real pods with node and age, and
   "no pods found" means genuinely none.
8. As an SRE, resolved incidents sit compactly below current operations.

## RED / GREEN

| Stage | Commit | Command | Result |
|---|---|---|---|
| RED | `156a36e` | `pytest -q apps/core/incidentgpt/tests/test_triage.py` | **30 failed, 1 passed** |
| GREEN | `5248250` | same target | **31 passed** |
| RED (lazy client) | — | `pytest -q ...::test_the_kubernetes_client_is_not_built_at_import_time` | **1 failed** |
| RED (partitioning) | — | `pytest -q ... -k "active or aged or newest or terminal"` | **5 failed** |
| RED (node errors) | — | `pytest -q ... -k node` | **1 failed, 3 passed** |
| GREEN + refactor | `2ce5dd1` | `pytest -q` (full suite) | **281 passed** |

Every RED failure was a missing implementation (`AttributeError` on
`triage.is_actionable_alert`, `overall_state`, `service_state`,
`service_totals`, `is_infrastructure_service`, `pipeline_stage`,
`deduplicate_incidents`, `format_age`, `partition_incidents`) or the
specific defect under test. None was a setup or syntax failure.

The single pass in the first RED run was
`test_a_genuinely_empty_namespace_returns_no_rows`, which the old
`workload_status` satisfied incidentally by returning `[]` — including
when the query failed, which is exactly what its sibling test pins.

## Test specification

| # | What is guaranteed | Test | Type | Result |
|---|---|---|---|---|
| 1 | `InfoInhibitor` and `Watchdog` never mark the system unhealthy | `test_an_infrastructure_alert_alone_does_not_degrade_the_system` | unit | PASS |
| 2 | An alert with no `failure_family` is not actionable | `test_an_alert_with_no_failure_family_is_not_actionable` | unit | PASS |
| 3 | A not-ready pod or node is CRITICAL | `test_a_pod_that_is_not_ready_is_critical`, `test_a_node_that_is_not_ready_is_critical` | unit | PASS |
| 4 | High error rate is CRITICAL before any alert fires | `test_a_high_error_rate_is_critical_even_with_no_alert_yet` | unit | PASS |
| 5 | A service is degraded only by *its own* alert | `test_another_services_alert_does_not_degrade_this_one` | unit | PASS |
| 6 | `loadgen` is excluded from the healthy-services count | `test_infrastructure_services_are_excluded_from_the_healthy_count` | unit | PASS |
| 7 | Pipeline stage is derived from what a record contains | `test_a_converged_incident_with_a_diagnosis_reports_diagnosing` | unit | PASS |
| 8 | Repeated signals for one incident collapse to one card | `test_signals_for_the_same_workload_and_family_collapse_to_one` | unit | PASS |
| 9 | The strongest-scoring signal represents the group | `test_the_strongest_signal_represents_the_group` | unit | PASS |
| 10 | The same workload failing hours later is a new incident | `test_incidents_far_apart_in_time_are_not_the_same_incident` | unit | PASS |
| 11 | A failed pod query raises rather than reading as an empty namespace | `test_an_unreachable_api_is_an_error_not_an_empty_namespace` | unit | PASS |
| 12 | A forbidden node query is not a cluster with no nodes | `test_a_forbidden_node_query_is_an_error_not_a_cluster_with_no_nodes` | unit | PASS |
| 13 | The Kubernetes client is built on use, not at import | `test_the_kubernetes_client_is_not_built_at_import_time` | unit | PASS |
| 14 | Aged-out incidents are not presented as resolved | `test_aged_out_incidents_are_marked_as_not_verified_closed` | unit | PASS |
| 15 | Deep links carry the pod and the incident window | `test_a_logs_link_is_scoped_to_the_pod_and_the_incident_window` | unit | PASS |
| 16 | Datasource UIDs match Grafana's provisioning | `test_link_datasource_uids_match_what_grafana_is_provisioned_with` | unit | PASS |
| 17 | A Prometheus outage leaves health empty rather than wrong | `test_a_prometheus_outage_leaves_health_empty_rather_than_wrong` | unit | PASS |
| 18 | Utilisation is grouped by container, not job | `test_service_health_reads_rates_by_job_and_utilisation_by_container` | unit | PASS |

## Live verification

Rendered from the deployed cluster, not from fixtures:

```
overall state: HEALTHY
  services healthy     3/3     (loadgen excluded)
  pods ready           4/4
  nodes ready          3/3
  firing alerts        0
  error rate           0.0%
  p95 latency          97ms
pods rows: 4
sections: Services, Active incidents, Pods, Recently resolved, Tools
```

## Coverage

`pytest --cov=incidentgpt.narrative --cov=incidentgpt.triage`

| Module | Before | After |
|---|---|---|
| `triage.py` | 67% | **94%** |
| `narrative.py` | 64% | **93%** |

Above the 80% threshold. The additions were mostly the deep-link
builders and the Prometheus adapters, both places where a fault is
silent rather than loud.

## Defects this cycle exposed

Three, all the same shape — a failure rendered as a confident wrong
value rather than as an error:

1. **Pods always empty.** `api/app.py` imports `api/ui.py` at line 24
   and loads kube config at line 32, so the client built in the module
   body was unconfigured and pointed at `localhost:80`. Every query
   failed, and the page said "no pods found".
2. **Nodes reported 0/0.** The service account had no `list nodes`
   permission; the swallowed 403 displayed as a cluster with no nodes,
   which is not a state that can exist. Fixed with a read-only `nodes`
   ClusterRole.
3. **Every incident looked active.** Nothing marks an incident closed
   until Phase 12, so all 126 records were `open` and the page rendered
   122KB of "current" incidents. Active now means open *and* recent;
   the rest are flagged `aged_out`, never called resolved.

## Known gaps

- `reasoning_confidence` renders as `n/a (LLM reasoning not enabled)`.
  The Reasoning Engine is built and unit-tested but not wired into the
  live pipeline, so there is no value to show and inventing one was not
  an option.
- Approve/Reject controls render disabled. Remediation is Phase 12; the
  controls exist so the stage is visible, and they say why they are
  inert.
- No E2E browser test. The page is server-rendered with no client-side
  behaviour, so its logic is covered by unit tests and its output by the
  live render above.
