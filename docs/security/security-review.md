# Security review (Task 24)

**Scope.** The credentials, Kubernetes permissions, approval controls and remediation policy chain of IncidentGPT,
as deployed on the local kind cluster and on the AKS cluster. **Method.** Reading the code and manifests, running
the existing and new tests, and checking the live AKS cluster read-only (a server-side dry run). **Date.**
2026-11-12. **What this is.** A self-review by the project team with Claude Code, not an independent audit. The
Project Manager reported on 2026-11-30 that the Project Sponsor approved it at the security checkpoint (the sponsor's
name, the date of approval, its form and the written confirmation are still to be added). That approval does not
change any finding: the deferred ones (F6, F10, F11) and the open items for the owner (F9) stand as written below.
Where a finding is fixed, the test that proves it is named, so it can be re-run.

## Summary

| # | Finding | Status |
|---|---|---|
| F1 | Core's `/internal/*` routes were unauthenticated | **Fixed** in this change |
| F2 | Credentials were committed in manifests, scripts and a CLI default | **Fixed** in the code; **rotation is still to do** on running clusters |
| F3 | The approver's name is a typed form field, so the audit trail rested on it | **Partly fixed**: the signed-in account is now recorded too |
| F4 | Kubernetes RBAC: what Core and the Watcher may do | Reviewed, **accepted** (one residual risk) |
| F5 | The remediation policy chain and rejected actions | Reviewed, **sound**; route-level proof added |
| F6 | `incident_events` (the audit trail) is not append-only at the database | **Deferred** (small migration recommended) |
| F7 | Exposure of the console and Core to the internet | **Guidance**: keep Core private |
| F8 | Dashboards without authentication (Chaos Mesh), Grafana's admin password | Grafana **fixed**; Chaos Mesh **accepted** (private) |
| F9 | Supabase sign-up, the Lovable ingest token, the public tunnel | **Open** for the owner |
| F10 | No Kubernetes NetworkPolicies | **Deferred** |
| F11 | Planner and rollback hazards (Task 22) | **Deferred** to Task 22 |

## F1. `/internal/*` was open to anything that could reach the port

`POST /internal/incidents/trigger` opens incidents (and so starts AI calls) and `POST /internal/incidents/{id}/snapshot`
freezes evidence. The console's login gate lets `/internal/` through because the Watcher, Alertmanager and the
evaluation harness cannot sign in to a browser, and nothing else guarded the routes.

**Fix.** Both routes now need a shared bearer token, `INCIDENTGPT_INTERNAL_TOKEN` (`api/internal_auth.py`). It fails
closed: with no token configured, or one shorter than 32 characters, they answer 503 instead of admitting everyone;
a wrong or missing token is 401; the token is accepted in the `Authorization` header only, never in the URL, and is
compared in constant time. The three callers send it: the Watcher (`watcher/trigger.py`, which also logs loudly if the
token is unset or Core refuses it), Alertmanager (`httpConfig.authorization` from the Secret
`alertmanager-internal-token`), and the evaluation harness (`evaluation/runner.py`).

**Evidence.** `tests/test_internal_auth.py` (8 tests: unconfigured, too short, missing, wrong, token in the URL,
the right token, the snapshot route, `/health` stays open); `apps/watcher/tests/test_trigger.py` and
`apps/evaluation/tests/test_internal_token.py` for the callers; `tests/test_manifests_security.py` for the
Alertmanager wiring.

**Residual.** One shared token for all three callers (rotate with `create-secrets.ps1 -Rotate`); see F10 for the
missing network-level restriction.

## F2. Credentials committed in the repository

Found: the console password, session secret and API token as literal `value:` entries in the Core manifest; the
database URL (with its password) in the Core and Watcher manifests; the Postgres `Secret` committed with its
password; Grafana's admin password set to `admin` in the Helm values; and the same database password as a default
in the evaluation CLI and the AI-worker launcher.

**Fix.** Every credential now comes from a Kubernetes Secret created per cluster by `scripts/k8s/create-secrets.ps1`
(generated values; sent to `kubectl apply` on standard input, never written to disk or printed). The Core and
Watcher manifests read their Secrets with `envFrom`; the Postgres `Secret` object was removed from the manifest;
Grafana reads `grafana.admin.existingSecret`; the CLI and the launcher take the database URL from
`$DATABASE_URL` or the cluster Secret and carry no default. `start-gateway.ps1` reads the API token from the Secret.

**Evidence.** `tests/test_manifests_security.py` scans every manifest in the repo and fails if a credential-named
environment variable is a literal, a `Secret` object is committed, Grafana sets an admin password, or Core and the
Watcher do not read a Secret. `apps/evaluation/tests/test_cli_database_url.py` for the CLI. The generator was
validated against the AKS API server with `--dry-run=server` (nothing created) and its failure path was fixed after
that run found a PowerShell 5.1 stderr problem.

**Residual: act on this.** The old values are in git history, and clusters that predate this change still use them
(the database password `incidentgpt-dev-password` and the old console and token values). For any shared deployment
treat them as exposed: run `create-secrets.ps1`, restart Core and the Watcher, and change the database password
(`ALTER ROLE ...` then `-DatabasePassword`, see `docs/running-locally.md` section 1b). The script deliberately never
changes the database password itself.

## F3. Approval identity

The console has one shared operator account. The approver's name is typed into a form field, so the audit trail
(`incident_events.actor_id`, `remediation_outcome.approval.actor_id`) recorded whatever was typed.

**Fix (partial).** The login gate now hands the signed-in account to the routes (`auth.current_operator()`), and every
approval and rejection records it as `authenticated_as`, in the approval record and in the event payload, beside the
typed name. The typed name stays because the reviewers sign by name. Callers with no session are recorded exactly as
before.

**Evidence.** `tests/test_login_gate.py` (the gate exposes the account to a route, and does not leak it into the next
request), `tests/test_remediation_audit.py::TestAuthenticatedAccount`, `tests/test_decisions_once.py` (both routes
pass it).

**Residual.** With one shared account the typed name still cannot be verified: it proves who the operator *says* they
are, and `authenticated_as` proves which account was signed in. Per-person accounts or SSO are excluded by the
charter (Table 12). ADR-008 (hosted approve) requires verified identity before it is built.

## F4. Kubernetes RBAC

| Principal | Where | Grants |
|---|---|---|
| Core, reader | `demo` | `pods`, `services`, `deployments`, `replicasets`, `endpointslices`: get, list |
| Core, nodes | cluster | `nodes`: get, list |
| Core, remediator | `demo` | `pods`: delete; `replicasets`: get, list; `deployments`: get, patch; `deployments/scale`: get, patch |
| Watcher | `demo` | `pods`, `events`, `deployments`, `replicasets`: get, list, watch |

**Assessment.** Namespaced, read-only except the one remediator Role, whose verbs are exactly what the closed
action catalogue needs (restart a pod, roll back a Deployment, scale a Deployment); the policy engine declares the
same verbs (`GRANTED_VERBS`) and the API server is the enforcer. Nothing is cluster-wide except reading nodes. The
Watcher cannot change anything.

**Residual risk (accepted).** RBAC cannot restrict *which fields* of a Deployment may be patched, so a compromised
Core could set an arbitrary image in `demo`. It is mitigated by the human approval step, the policy chain (F5), the
single-namespace allowlist, and Core not being exposed (F7).

## F5. Policy chain and rejected actions

The engine is fail-closed and covered by 16 tests (`tests/test_policy.py`): no action, an action outside the
catalogue, a namespace outside the allowlist, a target that does not match the incident's scope, no target,
`scale_replicas` above the ceiling, scaling down, a missing parameter, too many attempts, a service account missing
a required verb, and an evaluator that raises (denies rather than propagating); an allowed plan still needs human
approval, and every violation is reported, not just the first.

**Added in this review.** The same properties at the route, where a mistake would actually reach the cluster
(`tests/test_decisions_once.py`): a plan the policy denies is refused with 403 and the executor is never called and
nothing is recorded; an incident with no actionable plan is refused with 409; a decision is recorded once (a double
click or stale tab cannot run the action twice).

## F6. The audit trail is not append-only at the database

The incident-memory table `incident_cases` is protected by a trigger: only the review columns may change, and
DELETE and TRUNCATE are refused (`0004_incident_memory.sql`). `incident_events`, the audit trail of detections,
approvals and verifications, has no such guard: the application only ever appends, but a database account with write
access could alter or delete rows.

**Recommendation (deferred, not built here).** A small migration adding the same kind of trigger to `incident_events`
(refuse UPDATE and DELETE and TRUNCATE). It was left out because it changes the schema, which is a deployment step of
its own.

## F7. Exposure

Core on AKS is private (a `ClusterIP` Service, reached by port-forward). `infra/azure/incidentgpt-core-service.yaml`
makes it a public `LoadBalancer`: **do not apply it.** With F1 and F2 fixed the internal routes and the credentials are
no longer the obstacle, but the console is a single shared account over plain HTTP with no rate limiting beyond a
short delay on a failed login, and approving from the internet needs TLS and per-person authentication first. The
hosted frontend reaches Core only through the read-only gateway (seven GET routes, its own bearer token, lockout after
repeated failures) and a Cloudflare quick tunnel; it has no write path, by design.

## F8. Dashboards

Grafana's admin password was `admin` in the Helm values; it now comes from the Secret `grafana-admin` (F2). The
Chaos Mesh dashboard runs with `securityMode: false` (no authentication; `infra/azure/chaos-mesh-values.yaml` and
`faults/chaos-mesh/values.yaml`). It is a `ClusterIP` service in the cluster; **keep it private**, and enable its
security mode before it is ever exposed.

## F9. Open items for the owner

* **Supabase sign-up** for the hosted app must be restricted (email confirmation, no open self-sign-up) so the
  operator allowlist is not the only barrier. This needs the Supabase dashboard and has not been checked.
* **The Lovable ingest token** was pasted into a chat message. On AKS it lives only in a Kubernetes Secret, but it
  should be rotated (delete and re-add the cluster in Lovable, then update the Secret).
* The tunnel is a laptop quick tunnel with a new address each run; there is no stable hostname or access policy.

## F10. No NetworkPolicies

Any pod in either cluster can reach Core, Postgres and Prometheus. Core's internal routes are now authenticated (F1),
the console needs a login, and Postgres needs its password (F2), but a NetworkPolicy set (default deny, allow
Watcher, Alertmanager and the console path to Core; allow Core, Watcher and the AI worker to Postgres) would add a
second layer. kind's default CNI does not enforce NetworkPolicies, so it would need testing on AKS. Deferred.

## F11. Planner and rollback hazards (tracked on Task 22)

Found on 3 Nov and not fixed: the planner read its own scale-out as a recent deployment change and flipped a CPU
incident's plan to `rollback_deployment`; `rollback_deployment` undoes to the previous revision without checking it,
and once restored a known-bad ReplicaSet. Both are policy-chain hazards: the human approval step is what stopped them
being worse. They belong to Task 22.

## Rolling this out

The changes are **not deployed** by merging. Order, for each cluster:

1. `scripts/k8s/create-secrets.ps1` (keeps an existing database password and Secrets; creates the rest).
2. Apply the Core and Watcher manifests and the Alertmanager config (they read the new Secrets; Core answers 503
   on `/internal/*` until it has a token, and a Watcher without one logs a warning), then restart both pods.
3. Set `$env:INCIDENTGPT_INTERNAL_TOKEN` for the evaluation harness, and use `-Kubeconfig` with the gateway and the
   AI-worker launcher if they should talk to the AKS cluster.
4. Change the database password (F2), then re-run the script with `-DatabasePassword`.
5. Helm values for Grafana take effect on the next `helm upgrade` (create the `grafana-admin` Secret first).
