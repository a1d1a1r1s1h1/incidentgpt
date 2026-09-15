# TDD evidence: Remediation (Phase 12)

## Source

`docs/adr` design spec's Remediation Planner / Policy Engine / Human
Approval Gate / Execution Service / Verification sections, and the
plan file's Phase 12 line item. No `*.plan.md` -- built module by
module, each following the design spec's own pipeline order:
Planner -> Policy Engine -> Verification -> Execution -> wired into
the live enrichment loop and the UI's approval gate.

Test runner: `.venv/Scripts/python.exe -m pytest`.

## User journeys

1. As an SRE, an incident that has converged on a diagnosis shows a
   concrete recommended action, drawn from that category's runbook --
   not a guess and not a generic "investigate further".
2. As an SRE, two categories (network_latency, dependency_outage)
   never show a remediation action, because their own runbooks say
   the obvious fix (restart the victim) makes things worse.
3. As an SRE, before I can approve anything, the system tells me
   whether its own policy would even allow it -- I never approve
   something that is about to be silently denied.
4. As an SRE, approving requires my name, is logged, and immediately
   attempts the action through the real Kubernetes API -- never a
   silent no-op and never something that ran without my decision on
   record.
5. As an SRE, I can reject a plan, and the incident then shows as
   rejected, not as "still awaiting approval" forever.
6. As an SRE, after an approved action runs, I can ask the system to
   verify it against the same evidence the diagnosis was scored on --
   and if a new critical problem appeared instead, that is not
   reported as success.
7. As an SRE, the investigation workspace's five remediation nodes
   show real status for this specific incident, not a Phase-12-shaped
   placeholder.

## RED / GREEN

| Module | RED | GREEN | Result |
|---|---|---|---|
| Planner | `ImportError: cannot import name 'planner'` | `pytest test_remediation.py` | 14 passed |
| Policy Engine | `ImportError: cannot import name 'engine'` (policy) | `pytest test_policy.py` | 16 passed |
| Verification | `ImportError: cannot import name 'engine'` (verification) | `pytest test_verification.py` | 11 passed |
| Execution | `ImportError: cannot import name 'execution'` | `pytest test_execution.py` | 11 passed |
| triage.pipeline_stage (new statuses) | 4 failed (`AWAITING APPROVAL` instead of the new terminal statuses) | `pytest test_triage.py` | 53 passed |
| pipeline.build_graph (remediation nodes) | 15 failed (`unavailable` instead of real status) | `pytest test_pipeline_graph.py` | 35 passed |

Every RED failure was a missing implementation or the specific defect
under test (a fixture bug in `test_execution.py`'s own `_CallLog.record`
shadowing `name=` is called out separately below, since it was a bug
in the test double, not in the code under test).

## Test specification

| # | What is guaranteed | Test | Result |
|---|---|---|---|
| 1 | Every candidate action is drawn from the runbook's own "Known remediations" text | `test_memory_exhaustion_*`, `test_cpu_throttling_*`, `test_failed_deployment_recommends_a_rollback` | PASS |
| 2 | A correlated recent deploy prefers rollback over restart/scale | `test_memory_exhaustion_after_a_correlated_deploy_recommends_a_rollback_instead`, `test_cpu_throttling_after_a_correlated_deploy_recommends_a_rollback_instead` | PASS |
| 3 | network_latency and dependency_outage never propose an action | `test_network_latency_has_no_automated_remediation`, `test_dependency_outage_has_no_automated_remediation` | PASS |
| 4 | An unregistered category gets no plan, not a default one | `test_an_unregistered_category_has_no_plan_rather_than_a_guess` | PASS |
| 5 | scale_replicas never scales down and is capped | `test_scale_replicas_never_recommends_scaling_down`, `test_scale_replicas_is_capped_rather_than_unbounded` | PASS |
| 6 | Every policy gate fails closed (unknown action, missing target, missing parameter, a check that raises) | `test_a_plan_with_no_action_is_denied_rather_than_evaluated`, `test_a_plan_with_no_target_is_denied`, `test_scale_replicas_missing_a_required_parameter_is_denied`, `test_an_evaluator_that_raises_denies_rather_than_propagating` | PASS |
| 7 | A target outside the incident's own scope is always denied | `test_a_target_that_does_not_match_the_incidents_own_scope_is_denied` | PASS |
| 8 | Rate limiting stops repeated attempts | `test_repeated_attempts_past_the_limit_are_denied` | PASS |
| 9 | Every allowed decision still requires human approval | `test_an_allowed_decision_still_requires_human_approval` | PASS |
| 10 | Verification compares the same feature the diagnosis was scored on, per category | `test_memory_exhaustion_is_verified_when_no_further_oom_kill_occurs`, `test_cpu_throttling_is_verified_once_back_under_the_routine_baseline`, `test_failed_deployment_is_verified_once_containers_start_cleanly` | PASS |
| 11 | A recovered symptom with a new critical alert is NOT verified | `test_a_recovered_symptom_with_a_new_critical_alert_is_not_verified` | PASS |
| 12 | Infrastructure alerts never count as a new critical symptom | `test_infrastructure_alerts_never_count_as_a_new_critical_symptom` | PASS |
| 13 | diagnosis_verified is never a field this module produces | `test_diagnosis_verified_is_never_a_field_this_module_produces` | PASS |
| 14 | Every Execution action dry-runs before the real call, and a dry-run failure stops the real one | `test_restart_pod_dry_runs_before_the_real_delete`, `test_restart_pod_is_not_applied_when_the_dry_run_fails`, `test_rollback_deployment_dry_run_failure_prevents_the_real_patch` | PASS |
| 15 | Execution re-validates the catalog and required parameters independently of the Policy Engine | `test_scale_replicas_without_a_target_replicas_parameter_is_refused`, `test_an_action_outside_the_catalog_is_refused_without_touching_the_cluster` | PASS |
| 16 | rollback_deployment finds the true previous revision, and refuses when there is none | `test_rollback_deployment_patches_to_the_previous_revisions_template`, `test_rollback_deployment_with_no_previous_revision_is_refused` | PASS |
| 17 | A rejected plan does not perpetually report AWAITING APPROVAL | `test_a_rejected_plan_does_not_perpetually_await_approval` | PASS |
| 18 | Failed execution and failed verification are reported distinctly from "still in progress" | `test_a_failed_execution_is_reported_distinctly_from_still_remediating`, `test_a_failed_verification_is_reported_distinctly_from_verified` | PASS |
| 19 | The workspace's five remediation nodes reflect real per-incident state, not a Phase-12 placeholder | `test_remediation_plan_names_the_recommended_action`, `test_policy_check_denies_a_plan_outside_its_scope`, `test_approval_reflects_a_recorded_rejection`, `test_execute_reports_a_failure_distinctly_from_pending`, `test_verify_reports_a_failed_recovery_distinctly` | PASS |

## A defect this cycle exposed, and one it didn't

**In the test double, not the code under test.** `test_execution.py`'s
first `_CallLog.record(self, name, **kwargs)` shadowed the `name=`
keyword every fake client method logged with, so seven tests failed
with `TypeError: got multiple values for argument 'name'` before any
assertion ran. Renamed the log method's own parameter
(`call_name`) -- worth recording because it looked, for a moment,
exactly like the fixture uncovering a real bug, and wasn't.

**Caught before it shipped, by the pre-existing tests.** The first
draft of `remediation/repository.py` wrote `remediation_plan` as
`{"plan": plan, "policy_decision": policy_decision}` and
unconditionally on every tick. `test_triage.py`'s pre-existing
`test_an_incident_with_a_remediation_plan_awaits_approval` (written in
an earlier cycle, before this one existed) already encoded a different,
flatter contract -- the column holding the plan directly, checked only
for truthiness. Writing it wrapped, and writing it even when the
Planner proposed no action, would have made every incident with any
category at all report AWAITING APPROVAL the moment it was diagnosed,
including the ones the Planner deliberately declined. Fixed before
committing: the plan is stored flat and only when `action` is not
`None`; the Policy Engine's verdict is recomputed on read rather than
cached alongside it.

## Live verification

Rendered from the deployed cluster against the full incident history,
not fixtures, after rebuilding and rolling out `incidentgpt/core:local`
with this cycle's code and reconfirming it was the code actually
running (`incidentgpt.remediation.catalog.MAX_REPLICAS == 6`,
`policy.engine.GRANTED_VERBS` present) rather than trusting the
rollout status alone:

```
incidents swept:              129
detail page failures:         0
workspace page failures:      0
remediation_plan node status: 88 complete, 17 abstained, 24 pending
policy_check node status:     88 complete (allowed), 41 pending
policy denials observed:      0
```

Every incident with an actionable plan was policy-allowed with zero
denials -- expected, since these are all real incidents in the demo
namespace with resolved scope, and the deny path is exercised by the
unit tests above rather than by anything in this live set.

One incident's rendered detail page, read directly rather than
summarized:

```
memory_exhaustion, score 0.6589
Remediation: restart_pod -> payment, risk LOW
"Restarting clears the immediate condition. This does not confirm
the diagnosis or address why it happened..."
[Approve] [Reject] forms present, both requiring a name
```

Its workspace graph: Remediation Plan `complete`, Policy Check
`complete` (and the furthest-reached / "current" node), Human
Approval / Execute / Verify all `pending` -- correct, since nothing
has been approved yet.

## Coverage

`pytest --cov=incidentgpt.remediation --cov=incidentgpt.policy --cov=incidentgpt.verification --cov=incidentgpt.pipeline --cov=incidentgpt.triage`

| Module | Coverage |
|---|---|
| `remediation/planner.py` | 100% |
| `remediation/catalog.py` | 100% |
| `policy/engine.py` | 100% |
| `verification/engine.py` | 100% |
| `pipeline.py` | 100% |
| `remediation/execution.py` | 88% |
| `remediation/repository.py` | 50% |
| `triage.py` | 94% |

`remediation/repository.py`'s 50% is pure `psycopg` I/O with no branch
logic worth a fake connection for -- validated live above instead,
the same convention `detector/repository.py` and
`correlation/repository.py` already follow. `execution.py`'s gaps are
mostly the second dry-run-vs-real-call branch of each action already
covered by its sibling test, plus one explicitly-unreachable dispatch
fallback.

## Known gaps

- **Historical incidents are not backfilled.** `incidents.remediation_plan`
  is only ever written during an enrichment tick, and older incidents
  finished their four ticks before this cycle's code existed. Their
  home-page card still shows DIAGNOSING rather than AWAITING APPROVAL,
  because that banner reads the stored column. Their detail and
  workspace pages are unaffected -- both always recompute the plan
  fresh from `correlation_result`/`scope`/`evidence_summary` rather
  than reading the stored column, so Approve/Reject work correctly on
  any incident regardless of when it was detected. Only the home
  page's at-a-glance stage label is stale for old incidents.
- **Verify is a manual action, not an automatic timer.** The design
  spec's `verification_window_seconds` is honest about how long was
  actually observed (elapsed time from execution to the click), not a
  fixed nominal number -- clicking immediately reports a very short
  window rather than a misleadingly precise one. A background timer
  that verifies automatically after a fixed delay was scoped out; it
  would need the same kind of supervised, restart-safe worker
  `context/enrichment.py` already is, and this cycle reused that
  worker for plan computation rather than adding a second one.
- **cordon_node is not implemented**, per the design spec's own
  documented reasoning (kind's node isolation caveat) -- see
  `remediation/catalog.py`'s docstring.
- **No live remediation has been executed or approved during this
  cycle.** Every check above is either a unit test or a read-only live
  render. Clicking Approve was left for the user -- the design's own
  human-approval-gate principle applies to this development process
  too, not only to the finished feature.
