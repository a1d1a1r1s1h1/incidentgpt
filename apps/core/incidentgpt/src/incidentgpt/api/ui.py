"""A thin read-only view over incidents.

Server-rendered HTML with no build step, no bundler and no separate
deployable -- it is reachable through the same port-forward as the API.
The design calls the frontend "thin"; this is the incident/diagnosis
half of it, plus the Phase 12 human approval gate: plain HTML forms
posting to /remediation/approve, /reject and /verify, with no
client-side JS to intercept or auto-submit them.

What it is actually for: a hypothesis_score is meant to be explainable,
and "0.35" on its own is not an explanation. Every view here shows the
decomposition -- which signals fired, how strongly, and what each
contributed -- next to the evidence they were derived from. Reading
those tables is how two separate defects were caught, both of which
looked like a perfectly ordinary passing score from the outside.
"""
from __future__ import annotations

import datetime
import html
import json
import os
from typing import Any

from fastapi import APIRouter, Form, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse

from kubernetes import client as k8s_client

from incidentgpt import db, narrative, pipeline, triage
from incidentgpt import diagnosis as effective
from incidentgpt.api import auth, theme
from incidentgpt.context import builder as context_builder
from incidentgpt.context.builder import ContextClients
from incidentgpt.context.clients import LokiClient, PrometheusClient, TempoClient
from incidentgpt.detector import repository
from incidentgpt.policy import engine as policy_engine
from incidentgpt.reasoning import repository as reasoning_repository
from incidentgpt.remediation import execution as remediation_execution
from incidentgpt.remediation import planner as remediation_planner
from incidentgpt.remediation import repository as remediation_repository
from incidentgpt.verification import engine as verification_engine
from incidentgpt.verification import window as verification_window

router = APIRouter()

_core_v1_client: Any = None
_apps_v1_client: Any = None


def core_v1() -> Any:
    """The Kubernetes client, built on first use rather than at import.

    api/app.py imports this module before it loads kube config, so a
    client constructed in this module's body gets no configuration at
    all and quietly points at localhost:80. Every pod query then failed,
    which the page rendered as "no pods found" -- the namespace looking
    empty when it had never actually been queried.

    Its own client rather than app.py's, because app.py imports this
    module and reaching back would be circular.
    """
    global _core_v1_client
    if _core_v1_client is None:
        _core_v1_client = k8s_client.CoreV1Api()
    return _core_v1_client


def apps_v1() -> Any:
    """Same lazy-build reasoning as core_v1() -- needed for
    scale_replicas and rollback_deployment, which act on Deployments."""
    global _apps_v1_client
    if _apps_v1_client is None:
        _apps_v1_client = k8s_client.AppsV1Api()
    return _apps_v1_client

# Styling: every screen shares the one stylesheet in theme.py (see its docstring).


def _esc(value: Any) -> str:
    return html.escape("" if value is None else str(value))


def _page(title: str, body: str, active: str = "") -> HTMLResponse:
    return HTMLResponse(theme.document(title, f"<div class='wrap'>{body}</div>", active=active))


def _when(value: Any) -> str:
    if isinstance(value, datetime.datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S UTC")
    return _esc(value)


def _row_score(item: dict[str, Any]) -> Any:
    """The number beside a diagnosis: the AI's own confidence when the AI made it, otherwise the rules'
    score. The rules' score next to the AI's category would read as the AI's certainty."""
    if item.get("diagnosis_source") == "ai" and item.get("reasoning_confidence") is not None:
        return item["reasoning_confidence"]
    return item["top_score"]


def _list_blurb() -> str:
    if effective.diagnosis_mode() == "ai":
        return (
            "The AI makes the diagnosis from the rules' ranked hypotheses, the runbooks and past "
            "incidents; the label says when the rules answered instead."
        )
    return (
        "Deterministic correlation only &mdash; no LLM and no "
        "retrieval are involved in these diagnoses yet."
    )


_NO_CAUSE_TEXT: dict[tuple[Any, Any], str] = {
    ("ai", "pending"): "the AI is still reasoning",
    ("ai", "abstained"): "the AI chose not to name a cause",
    ("ai", "proposed"): "the AI proposes a cause this system has no remediation for",
}


def _no_cause_text(incident: dict[str, Any]) -> str:
    return _NO_CAUSE_TEXT.get(
        (incident.get("diagnosis_source"), incident.get("diagnosis_state")),
        "not yet established &mdash; the evidence has not named a cause",
    )


def _verdict(score: Any, diagnosis: Any, label: str | None = None) -> str:
    """Abstention is shown as its own state, never as a low score.

    Declining under weak evidence and naming a wrong cause are
    different results with different consequences, and the whole design
    turns on keeping them apart.
    """
    pill = (
        f"<span class='pill diag'>{_esc(diagnosis)}</span>"
        if diagnosis
        else "<span class='pill abstain'>abstained</span>"
    )
    if label and label != effective.LABEL_RULES:
        pill += f"<div class='sig'>{_esc(label)}</div>"
    try:
        value = float(score)
    except (TypeError, ValueError):
        return pill
    width = max(0.0, min(1.0, value)) * 100
    return (
        f"{pill}"
        f"<div class='bar' style='margin-top:6px;max-width:220px'>"
        f"<i style='width:{width:.1f}%'></i></div>"
        f"<span class='mono muted'>{value:.4f}</span>"
    )


@router.get("/ui", response_class=HTMLResponse)
def incident_list(limit: int = 100) -> HTMLResponse:
    with db.get_connection() as conn:
        incidents = triage.with_effective_diagnosis(repository.list_incidents(conn, limit=limit))

    if not incidents:
        rows = "<tr><td colspan='6' class='empty'>No incidents recorded yet.</td></tr>"
    else:
        rows = "".join(
            "<tr>"
            f"<td class='mono'>{_when(item['detected_at'])}</td>"
            f"<td><a href='/ui/incidents/{_esc(item['incident_id'])}/workspace'>"
            f"{_esc(item['workload'] or '-')}</a>"
            f"<div class='sig'>{_esc(item['fingerprint'])}</div></td>"
            f"<td>{_verdict(_row_score(item), item['diagnosis'], item['diagnosis_label'])}</td>"
            f"<td class='mono'>{_esc(item['enrichment_ticks'])}</td>"
            f"<td class='mono'>{_esc(item['pipeline_version'] or '-')}</td>"
            f"<td class='mono muted'>{_esc(item['status'])}</td>"
            "</tr>"
            for item in incidents
        )

    body = (
        "<h1>Incidents</h1>"
        f"<p class='sub'>{_list_blurb()}</p>"
        "<table><thead><tr>"
        "<th>Detected</th><th>Workload</th><th>Diagnosis</th>"
        "<th>Ticks</th><th>Pipeline</th><th>Status</th>"
        f"</tr></thead><tbody>{rows}</tbody></table>"
    )
    return _page("IncidentGPT - incidents", body, active="incidents")


def _hypotheses_table(correlation: dict[str, Any]) -> str:
    hypotheses = correlation.get("hypotheses") or []
    if not hypotheses:
        return "<p class='empty'>No hypotheses were scored.</p>"

    top = correlation.get("top_category")
    rows = []
    for item in hypotheses:
        score = float(item.get("hypothesis_score") or 0.0)
        signals = item.get("signals") or []
        detail = "".join(
            f"<div class='sig'>{_esc(signal.get('name'))} "
            f"&times;{_esc(signal.get('activation'))} "
            f"&rarr; {_esc(signal.get('contribution'))}</div>"
            for signal in signals
        ) or "<div class='sig'>no signals fired</div>"
        marker = " &larr;" if item.get("category") == top else ""
        rows.append(
            "<tr>"
            f"<td><strong>{_esc(item.get('category'))}</strong>{marker}{detail}</td>"
            f"<td style='width:220px'><div class='bar'>"
            f"<i style='width:{max(0.0, min(1.0, score)) * 100:.1f}%'></i></div>"
            f"<span class='mono'>{score:.4f}</span></td>"
            "</tr>"
        )

    threshold = correlation.get("abstain_threshold")
    note = (
        f"<p class='threshold'>Abstention threshold &theta; = {_esc(threshold)}. "
        "A score is an unnormalised weighted sum of the signals shown, "
        "not a calibrated probability.</p>"
        if threshold is not None
        else ""
    )
    return f"<table><tbody>{''.join(rows)}</tbody></table>{note}"


def _evidence_table(summary: dict[str, Any]) -> str:
    if not summary:
        return "<p class='empty'>No evidence summary was built.</p>"

    rows = []
    for name, feature in sorted(summary.items()):
        value = feature.get("value")
        shown = "<span class='muted'>none</span>" if value is None else _esc(value)
        detail = feature.get("detail") or {}
        detail_html = (
            f"<div class='sig'>{_esc(json.dumps(detail, default=str))}</div>" if detail else ""
        )
        # evidence_refs are the point of the whole feature shape: one
        # that cannot say where its number came from is an unsourced
        # assertion, however plausible it looks.
        refs = feature.get("evidence_refs") or []
        refs_html = "".join(
            f"<div class='sig'>{_esc(ref)}</div>" for ref in refs
        ) or "<div class='sig'>no refs</div>"
        rows.append(
            f"<tr><td class='mono'>{_esc(name)}</td>"
            f"<td class='mono'>{shown}{detail_html}</td>"
            f"<td>{refs_html}</td></tr>"
        )

    return (
        "<table><thead><tr><th>Feature</th><th>Value</th><th>Derived from</th>"
        f"</tr></thead><tbody>{''.join(rows)}</tbody></table>"
    )


# --- remediation (Phase 12) -----------------------------------------------------


def _plan_and_policy(
    conn: Any, incident: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any], int]:
    """Always recomputed against live state, never trusted from a
    stale render -- the same posture Execution already takes toward
    its own caller. The one live read this adds beyond what the
    incident row already carries: current replica count, for a
    cpu_throttling plan, so an eventual scale_replicas target reflects
    the Deployment as it is right now rather than a stale enrichment
    tick's snapshot (or the Planner's conservative default of 1)."""
    scope = dict(incident.get("scope") or {})
    category = effective.from_incident(incident).category

    if category == "cpu_throttling" and scope.get("deployment"):
        try:
            deployment = apps_v1().read_namespaced_deployment(scope["deployment"], NAMESPACE)
            scope["current_replicas"] = deployment.spec.replicas
        except Exception:
            pass  # falls back to the Planner's own conservative default

    plan = remediation_planner.plan_remediation(category, scope, incident.get("evidence_summary"))
    attempts = remediation_repository.count_remediation_attempts(conn, incident["incident_id"])
    policy_decision = policy_engine.evaluate(
        {"scope": scope}, plan, granted_verbs=policy_engine.GRANTED_VERBS, recent_attempts=attempts
    )
    return plan, policy_decision, attempts


def _verify_controls(incident_id: str, execution: dict[str, Any]) -> str:
    """The Verify button, or a wait in its place until the minimum window has passed.

    A verdict is immutable and a check made seconds after a fix cannot show recovery, so before the
    window the button is disabled and says when it opens. The route enforces the same rule.
    """
    action = f"/ui/incidents/{incident_id}/remediation/verify"
    executed_at = verification_window.executed_at_of(execution)
    window_seconds = verification_window.min_window_seconds()
    remaining = (
        verification_window.seconds_remaining(executed_at, datetime.datetime.now(datetime.timezone.utc), window_seconds)
        if executed_at
        else 0
    )
    if executed_at and remaining > 0:
        opens = verification_window.clock(verification_window.opens_at(executed_at, window_seconds))
        return (
            f"<form method='post' action='{action}'><button type='submit' disabled>Verify now</button></form>"
            f"<p class='note'>Verification opens at {opens} (about {max(1, round(remaining / 60))} min from now). "
            "A check made earlier cannot show recovery, and a recorded verdict cannot be redone. "
            "Reload this page after that time.</p>"
        )
    return (
        f"<form method='post' action='{action}'>"
        "<button type='submit'>Verify now</button></form>"
        "<p class='note'>Compares the triggering evidence to a fresh read, right now, "
        "against the same feature the diagnosis was scored on.</p>"
    )


def _remediation_section(incident: dict[str, Any], plan: dict[str, Any], policy_decision: dict[str, Any]) -> str:
    incident_id = _esc(incident["incident_id"])
    outcome = incident.get("remediation_outcome") or {}
    approval = outcome.get("approval")
    execution = outcome.get("execution")
    verification = outcome.get("verification")

    if not plan.get("action"):
        reason = plan.get("no_action_reason") or "No diagnosis has converged yet."
        return f"<h2>Remediation</h2><p class='note'>{_esc(reason)}</p>"

    plan_html = (
        f"<p><strong>{_esc(plan['action'])}</strong> &rarr; "
        f"<code>{_esc(plan.get('target') or '?')}</code> "
        f"&middot; risk {_esc(plan['risk_level'])}</p>"
        f"<p class='note'>{_esc(plan['rationale'])}</p>"
    )

    if approval is None:
        if policy_decision["allowed"]:
            action_html = (
                f"<form method='post' action='/ui/incidents/{incident_id}/remediation/approve' class='approve'>"
                "<input name='actor' placeholder='Your name' required maxlength='80'>"
                "<button type='submit'>Approve</button></form>"
                f"<form method='post' action='/ui/incidents/{incident_id}/remediation/reject' class='approve'>"
                "<input name='actor' placeholder='Your name' required maxlength='80'>"
                "<button type='submit' class='reject'>Reject</button></form>"
            )
        else:
            violations = "".join(f"<li>{_esc(v)}</li>" for v in policy_decision["violations"])
            action_html = f"<div class='denied'><strong>Policy denied:</strong><ul>{violations}</ul></div>"
        return f"<h2>Remediation</h2>{plan_html}{action_html}"

    if approval.get("decision") == "rejected":
        return (
            f"<h2>Remediation</h2>{plan_html}"
            f"<p class='note'>Rejected by {_esc(approval.get('actor_id'))}.</p>"
        )

    execution_html = (
        f"<p><strong>Applied</strong> by {_esc(approval.get('actor_id'))}"
        f"{'' if execution and execution.get('applied') else ' &mdash; execution failed: ' + _esc((execution or {}).get('error'))}"
        "</p>"
    )

    verify_html = ""
    if execution and execution.get("applied") and verification is None:
        verify_html = _verify_controls(incident_id, execution)
    elif verification is not None:
        verdict = "Verified" if verification.get("remediation_verified") else "Not verified"
        verify_html = f"<p class='note'><strong>{_esc(verdict)}:</strong> {_esc(verification.get('reason') or 'trigger signal recovered, no new critical alerts')}</p>"

    return f"<h2>Remediation</h2>{plan_html}{execution_html}{verify_html}"


def _refuse_if_decided(incident: dict[str, Any]) -> None:
    """A decision is made once. The page only offers Approve and Reject while there is none, and this makes the
    routes hold to the same rule: a double click, a reload or a stale tab would otherwise run the action on the
    cluster again, or record a second rejection, and the incident's case is immutable."""
    approval = (incident.get("remediation_outcome") or {}).get("approval")
    if approval is not None:
        raise HTTPException(
            status_code=409,
            detail=f"this incident was already {approval.get('decision')} by {approval.get('actor_id') or 'someone'}; "
            "a decision is recorded once",
        )


@router.post("/ui/incidents/{incident_id}/remediation/approve")
def approve_remediation(incident_id: str, actor: str = Form(...)) -> RedirectResponse:
    actor = actor.strip() or "unknown"
    with db.get_connection() as conn:
        # First, and held until the commit: a second request for the same incident waits here, then sees the
        # decision the first one recorded and is refused, instead of acting on the same stale state.
        repository.lock_incident(conn, incident_id)
        incident = repository.get_incident(conn, incident_id)
        if incident is None:
            raise HTTPException(status_code=404, detail="incident not found")
        _refuse_if_decided(incident)

        plan, policy_decision, _attempts = _plan_and_policy(conn, incident)
        if not plan.get("action"):
            raise HTTPException(status_code=409, detail="no actionable remediation plan for this incident")
        if not policy_decision["allowed"]:
            raise HTTPException(
                status_code=403, detail="policy denied: " + "; ".join(policy_decision["violations"])
            )

        outcome = remediation_execution.apply_action(apps_v1(), core_v1(), NAMESPACE, plan)
        # Snapshotted now, not read back later: Alertmanager does not
        # keep a history of what was firing at an arbitrary past
        # moment, so "what was firing right before remediation" only
        # exists if it is captured at the moment remediation happens.
        outcome["pre_alerts"] = triage.active_alerts(_prometheus_client(), NAMESPACE)
        remediation_repository.record_execution(
            conn, incident_id, actor, plan, policy_decision, outcome, authenticated_as=auth.current_operator()
        )
        conn.commit()
    return RedirectResponse(f"/ui/incidents/{incident_id}", status_code=303)


@router.post("/ui/incidents/{incident_id}/remediation/reject")
def reject_remediation(incident_id: str, actor: str = Form(...)) -> RedirectResponse:
    actor = actor.strip() or "unknown"
    with db.get_connection() as conn:
        repository.lock_incident(conn, incident_id)
        incident = repository.get_incident(conn, incident_id)
        if incident is None:
            raise HTTPException(status_code=404, detail="incident not found")
        _refuse_if_decided(incident)

        plan, policy_decision, _attempts = _plan_and_policy(conn, incident)
        remediation_repository.record_rejection(
            conn, incident_id, actor, plan, policy_decision, authenticated_as=auth.current_operator()
        )
        conn.commit()
    return RedirectResponse(f"/ui/incidents/{incident_id}", status_code=303)


def _pods_that_are_gone(detail: dict[str, Any]) -> set[str]:
    """Of the pods a fix replaced, the ones that no longer exist, to leave out of the "after the fix" evidence.

    The execution record names them: `pod` for a restart, `replaced_pods` for a rollback. Only the ones that are
    gone are left out. A replaced pod that is STILL there and still failing is real evidence that the fix did not
    work. If the cluster cannot be listed, only a restart's pod is left out (what this did before rollbacks).
    """
    pod = detail.get("pod")
    replaced = detail.get("replaced_pods")
    recorded = {name for name in [pod, *(replaced if isinstance(replaced, list) else [])] if isinstance(name, str)}
    if not recorded:
        return set()
    try:
        existing = {item.metadata.name for item in core_v1().list_namespaced_pod(NAMESPACE).items}
    except Exception:
        return {pod} if isinstance(pod, str) else set()
    return recorded - existing


@router.post("/ui/incidents/{incident_id}/remediation/verify")
def verify_remediation_route(incident_id: str) -> RedirectResponse:
    with db.get_connection() as conn:
        repository.lock_incident(conn, incident_id)
        incident = repository.get_incident(conn, incident_id)
        if incident is None:
            raise HTTPException(status_code=404, detail="incident not found")

        outcome = incident.get("remediation_outcome") or {}
        execution_outcome = outcome.get("execution")
        if not execution_outcome or not execution_outcome.get("applied"):
            raise HTTPException(status_code=409, detail="nothing has been successfully executed yet")
        # The page stops offering Verify once there is a verdict. Without this, a double click recorded two
        # verdicts 409 ms apart, and each one is a permanent case.
        if outcome.get("verification") is not None:
            raise HTTPException(
                status_code=409, detail="this fix was already verified; a recorded verdict cannot be redone"
            )

        scope = incident.get("scope") or {}
        category = effective.from_incident(incident).category
        executed_at = datetime.datetime.fromisoformat(execution_outcome["executed_at"])
        now = datetime.datetime.now(datetime.timezone.utc)

        # Before anything is read or recorded: a verdict is immutable, and a check made seconds after a
        # fix has no post-fix evidence to compare, so it would record "not recovered" for good.
        window_seconds = verification_window.min_window_seconds()
        remaining = verification_window.seconds_remaining(executed_at, now, window_seconds)
        if remaining > 0:
            opens = verification_window.clock(verification_window.opens_at(executed_at, window_seconds))
            raise HTTPException(
                status_code=409,
                detail=(
                    f"too early to verify: verification opens at {opens} ({remaining} more seconds). "
                    "A check made earlier cannot show recovery, and a recorded verdict cannot be redone."
                ),
            )

        # Rebuilt the same way every other evidence window in this
        # system is built -- not a second, parallel query path that
        # could drift from the one the diagnosis itself was scored on.
        # No lookback: the window must start at the fix. With the default 10 minutes, OOM kills (or throttling,
        # or start failures) from just BEFORE the fix were counted as after it, for good, because the window is
        # anchored to the fix and not to now. A normal run always has such events, so verification could not pass.
        # The pods the fix removed are left out too: while one is deleted the watcher records its dying updates, whose
        # status still says OOMKilled (a restart) or ImagePullBackOff (a rollback), and those would read as "not
        # recovered" after every such fix.
        _raw, post_summary, _pointers = context_builder.build_context(
            context_clients(),
            conn,
            scope,
            executed_at,
            now=now,
            lookback=datetime.timedelta(0),
            exclude_pods=_pods_that_are_gone(execution_outcome.get("detail") or {}),
            # Where each pod ended up, not its peak: a replica a fix adds has a startup burst of CPU that is not
            # the fault, and one throttled sample from it failed a check whose stressed pod had long recovered.
            end_of_window=True,
        )
        post_alerts = triage.active_alerts(_prometheus_client(), NAMESPACE)

        verification = verification_engine.verify_remediation(
            category,
            incident.get("evidence_summary"),
            post_summary,
            pre_alerts=outcome.get("pre_alerts") or [],
            post_alerts=post_alerts,
            verification_window_seconds=max(0, int((now - executed_at).total_seconds())),
        )
        remediation_repository.record_verification(conn, incident_id, verification)
        conn.commit()
    return RedirectResponse(f"/ui/incidents/{incident_id}", status_code=303)


@router.get("/ui/incidents/{incident_id}", response_class=HTMLResponse)
def incident_detail(incident_id: str) -> HTMLResponse:
    with db.get_connection() as conn:
        incident = repository.get_incident(conn, incident_id)
        if incident is None:
            raise HTTPException(status_code=404, detail="incident not found")
        plan, policy_decision, _attempts = _plan_and_policy(conn, incident)

    scope = incident.get("scope") or {}
    correlation = incident.get("correlation_result") or {}
    eff = effective.from_incident(incident)

    facts = {
        "Detected": _when(incident["detected_at"]),
        "Fingerprint": incident["fingerprint"],
        "Status": incident["status"],
        "Enrichment ticks": incident["enrichment_ticks"],
        "Pod": scope.get("pod"),
        "Deployment": scope.get("deployment"),
        "Node": scope.get("node"),
        "Upstream": ", ".join(scope.get("upstream_services") or []) or "-",
        "Downstream": ", ".join(scope.get("downstream_services") or []) or "-",
        "Pipeline version": correlation.get("correlation_version") or "-",
        "Snapshot": incident.get("evidence_snapshot_id") or "-",
    }
    facts_html = "".join(
        f"<dt>{_esc(key)}</dt><dd>{_esc(value)}</dd>" for key, value in facts.items()
    )

    title = scope.get("deployment") or incident["fingerprint"]
    body = (
        "<a class='back' href='/ui'>&larr; all incidents</a>"
        f"<h1>{_esc(title)}</h1>"
        f"<p class='sub'><a href='/ui/incidents/{_esc(incident_id)}/workspace'>"
        "Open investigation workspace &rarr;</a></p>"
        f"<p class='sub'>{_verdict(eff.confidence if eff.source == 'ai' and eff.confidence is not None else correlation.get('top_score'), eff.category, eff.label)}</p>"
        f"<div class='card'><dl class='kv'>{facts_html}</dl></div>"
        "<h2>Ranked hypotheses</h2>"
        f"{_hypotheses_table(correlation)}"
        "<h2>Evidence summary</h2>"
        f"{_evidence_table(incident.get('evidence_summary') or {})}"
        f"{_remediation_section(incident, plan, policy_decision)}"
    )
    return _page(f"Incident - {title}", body, active="incidents")


# --- triage home -----------------------------------------------------

NAMESPACE = os.environ.get("DEMO_NAMESPACE", "demo")
PROMETHEUS_URL = os.environ.get(
    "PROMETHEUS_URL", "http://kps-kube-prometheus-stack-prometheus.monitoring:9090"
)
LOKI_URL = os.environ.get("LOKI_URL", "http://loki.monitoring:3100")
TEMPO_BASE_URL = os.environ.get("TEMPO_BASE_URL", "http://tempo.monitoring:3200")


def _basic_auth_from_env(prefix: str) -> tuple[str, str] | None:
    """None (no credentials sent) for the in-cluster stores this
    project runs against locally. A hosted store -- Grafana Cloud, for
    the optional cloud-hosted path in infra/azure -- requires HTTP
    Basic Auth on every request; set `{prefix}_BASIC_AUTH_USER` and
    `{prefix}_BASIC_AUTH_PASSWORD` to turn it on without touching any
    call site."""
    user = os.environ.get(f"{prefix}_BASIC_AUTH_USER")
    password = os.environ.get(f"{prefix}_BASIC_AUTH_PASSWORD")
    if user and password:
        return (user, password)
    return None


def _prometheus_client() -> PrometheusClient:
    return PrometheusClient(PROMETHEUS_URL, auth=_basic_auth_from_env("PROMETHEUS"))


def _loki_client() -> LokiClient:
    return LokiClient(LOKI_URL, auth=_basic_auth_from_env("LOKI"))


def _tempo_client() -> TempoClient:
    return TempoClient(TEMPO_BASE_URL, auth=_basic_auth_from_env("TEMPO"))


_context_clients: ContextClients | None = None


def context_clients() -> ContextClients:
    """Same lazy-build reasoning as core_v1()/apps_v1() -- a separate
    bundle from api/app.py's own, since app.py imports this module and
    reaching back for its instance would be circular. Only used by
    Verification's post-remediation evidence rebuild; the triage views
    above talk to Prometheus directly, without needing logs or traces."""
    global _context_clients
    if _context_clients is None:
        _context_clients = ContextClients(
            prometheus=_prometheus_client(),
            loki=_loki_client(),
            tempo=_tempo_client(),
            k8s_core=core_v1(),
        )
    return _context_clients


def _sparkline(points: list[float], width: int = 200, height: int = 26) -> str:
    """A shape, not a chart.

    One current number cannot tell "recovering" from "about to get
    worse", and those call for opposite actions. No axes, because this
    is for the direction of travel -- the figure itself is in the cell
    directly above it.
    """
    if len(points) < 2:
        return ""
    lowest, highest = min(points), max(points)
    span = (highest - lowest) or 1.0
    step = width / (len(points) - 1)
    coords = " ".join(
        f"{index * step:.1f},{height - ((value - lowest) / span) * (height - 4) - 2:.1f}"
        for index, value in enumerate(points)
    )
    return (
        f"<svg class='spark' width='{width}' height='{height}' "
        f"viewBox='0 0 {width} {height}' preserveAspectRatio='none' aria-hidden='true'>"
        f"<polyline points='{coords}' fill='none' stroke='currentColor' "
        f"stroke-width='1.5' opacity='0.55'/></svg>"
    )


def _incident_cards(incidents: list[dict[str, Any]]) -> str:
    if not incidents:
        return "<p class='empty'>No incidents recorded.</p>"
    cards = []
    for item in incidents:
        diagnosis = item.get("diagnosis")
        # An abstention gets its own colour and its own words rather
        # than a diagnosis-shaped card with a quieter label.
        klass = "inc" if diagnosis else "inc abstained"
        plain = (
            narrative.CATEGORY_PLAIN.get(diagnosis, (diagnosis, ""))[0]
            if diagnosis
            else "the evidence was not strong enough to name a cause"
        )
        cards.append(
            f"<a class='{klass}' href='/ui/incidents/{_esc(item['incident_id'])}'>"
            f"<h3>{_esc(item['workload'] or item['fingerprint'])}</h3>"
            f"<p>{_esc(plain)} &middot; {_when(item['detected_at'])}</p></a>"
        )
    return "".join(cards)


def _severity(incident: dict[str, Any]) -> str:
    try:
        score = float(incident.get("top_score") or 0.0)
    except (TypeError, ValueError):
        score = 0.0
    if not incident.get("diagnosis"):
        return "INFO"
    return "CRITICAL" if score >= 0.7 else "DEGRADED"


# --- operations console rendering -------------------------------------------------

_STATUS_MESSAGES = {
    "HEALTHY": "All monitored services are healthy.",
    "DEGRADED": "One or more services require attention.",
    "CRITICAL": "A production-impacting incident is in progress.",
}
_STABILITY_MESSAGES = {
    "HEALTHY": "System stable — no active incidents detected.",
    "DEGRADED": "System degraded — active incident under investigation.",
    "CRITICAL": "System critical — immediate attention required.",
}


def _status_display(state: str) -> str:
    # The backend's own vocabulary (triage.overall_state, tested and
    # used everywhere else) stays HEALTHY/DEGRADED/CRITICAL; only the
    # console's own badge spells the healthy case "STABLE". A display
    # synonym, not a second status value to keep in sync.
    return "STABLE" if state == "HEALTHY" else state


def _format_bytes_per_sec(bps: float) -> str:
    for unit, threshold in (("GB/s", 1e9), ("MB/s", 1e6), ("KB/s", 1e3)):
        if bps >= threshold:
            return f"{bps / threshold:.1f} {unit}"
    return f"{bps:.0f} B/s"


def _area_chart(points: list[float], width: int = 320, height: int = 68, chart_id: str = "c") -> str:
    """A sparkline with a filled gradient under it -- the same "shape,
    not a chart" reasoning _sparkline already documents (no axes; the
    number above it is the value), just sized and styled for the
    monitoring section rather than an inline table cell."""
    if len(points) < 2:
        return f"<svg class='mon-chart' width='{width}' height='{height}'></svg>"
    lowest, highest = min(points), max(points)
    span = (highest - lowest) or 1.0
    step = width / (len(points) - 1)
    coords = [
        (index * step, height - ((value - lowest) / span) * (height - 10) - 5)
        for index, value in enumerate(points)
    ]
    line = " ".join(f"{x:.1f},{y:.1f}" for x, y in coords)
    area = f"0,{height} {line} {width},{height}"
    gradient_id = f"grad-{_esc(chart_id)}"
    return (
        f"<svg class='mon-chart' width='{width}' height='{height}' "
        f"viewBox='0 0 {width} {height}' preserveAspectRatio='none' aria-hidden='true'>"
        f"<defs><linearGradient id='{gradient_id}' x1='0' y1='0' x2='0' y2='1'>"
        "<stop offset='0%' stop-color='currentColor' stop-opacity='0.32'/>"
        "<stop offset='100%' stop-color='currentColor' stop-opacity='0'/></linearGradient></defs>"
        f"<polygon points='{area}' fill='url(#{gradient_id})' stroke='none'/>"
        f"<polyline points='{line}' fill='none' stroke='currentColor' stroke-width='2'/></svg>"
    )


def _hero_html(state: str, refreshed: str) -> str:
    return (
        "<div class='hero glass'>"
        "<div class='hero-title'>"
        f"<span class='pulse-dot {state}'></span>"
        "<div><h1>IncidentGPT</h1>"
        "<p class='hero-sub'>AI-assisted incident operations console</p></div></div>"
        "<div class='hero-status'>"
        f"<span class='status-badge {state}'>{_esc(_status_display(state))}</span>"
        f"<span class='status-msg'>{_esc(_STATUS_MESSAGES.get(state, ''))}</span>"
        f"<span class='status-time'>Last updated {_esc(refreshed)}</span>"
        "</div></div>"
    )


def _kpi(label: str, value: str, level: str = "") -> str:
    return (
        "<div class='kpi glass glass-hover'>"
        f"<span class='kpi-label'>{_esc(label)}</span>"
        f"<b class='kpi-value {level}'>{_esc(value)}</b></div>"
    )


def _kpi_strip_html(
    active_count: int,
    healthy_services: int,
    total_services: int,
    cpu_pct: float,
    mem_pct: float,
    net_bps: float,
    alerts_count: int,
) -> str:
    cards = (
        _kpi(
            "Active incidents", str(active_count),
            "" if active_count == 0 else ("bad" if active_count > 2 else "warn"),
        )
        + _kpi(
            "Healthy services", f"{healthy_services}/{total_services}",
            "ok" if healthy_services == total_services else "warn",
        )
        + _kpi(
            "CPU utilization", f"{cpu_pct * 100:.0f}%",
            "bad" if cpu_pct >= triage.CPU_WARNING else ("warn" if cpu_pct >= 0.75 else ""),
        )
        + _kpi(
            "Memory utilization", f"{mem_pct * 100:.0f}%",
            "bad" if mem_pct >= triage.MEMORY_WARNING else ("warn" if mem_pct >= 0.75 else ""),
        )
        + _kpi("Network bandwidth", _format_bytes_per_sec(net_bps))
        + _kpi("Active alerts", str(alerts_count), "" if alerts_count == 0 else "warn")
    )
    return f"<div class='kpi-grid'>{cards}</div>"


def _live_monitoring_html(
    cpu_trend: list[float], mem_trend: list[float], net_trend: list[float],
    cpu_pct: float, mem_pct: float, net_bps: float,
    ready_pods: int, total_pods: int, pods_error: str | None,
    ready_nodes: int, total_nodes: int, nodes_error: str | None,
    restarting: int, avg_response_seconds: float,
) -> str:
    def _mon_card(label: str, value: str, trend: list[float], chart_id: str) -> str:
        return (
            "<div class='mon-card glass glass-hover'><div class='mon-head'>"
            f"<span>{_esc(label)}</span><b>{_esc(value)}</b></div>"
            f"{_area_chart(trend, chart_id=chart_id)}</div>"
        )

    charts = (
        _mon_card("CPU utilization trend", f"{cpu_pct * 100:.1f}%", cpu_trend, "cpu")
        + _mon_card("Memory utilization trend", f"{mem_pct * 100:.1f}%", mem_trend, "mem")
        + _mon_card("Network bandwidth trend", _format_bytes_per_sec(net_bps), net_trend, "net")
    )

    def _fact(label: str, value: str, level: str = "") -> str:
        return f"<div class='fact glass'><span>{_esc(label)}</span><b class='{level}'>{_esc(value)}</b></div>"

    facts = (
        _fact(
            "Ready pods", "unknown" if pods_error else f"{ready_pods}/{total_pods}",
            "warn" if pods_error else ("" if ready_pods == total_pods else "bad"),
        )
        + _fact(
            "Healthy nodes", "unknown" if nodes_error else f"{ready_nodes}/{total_nodes}",
            "warn" if nodes_error else ("" if ready_nodes == total_nodes else "bad"),
        )
        + _fact("Restarting pods", "unknown" if pods_error else str(restarting),
                "warn" if pods_error or restarting else "")
        + _fact(
            "Avg response time", f"{avg_response_seconds * 1000:.0f}ms",
            "warn" if avg_response_seconds >= triage.LATENCY_WARNING_SECONDS else "",
        )
    )
    return (
        "<h2 class='dash-h'>Live infrastructure monitoring</h2>"
        f"<div class='mon-grid'>{charts}</div>"
        f"<div class='mon-facts'>{facts}</div>"
    )


def _stability_banner_html(state: str) -> str:
    return (
        f"<div class='stability glass {state}'><span class='dot-ring'></span>"
        f"<b>{_esc(_STABILITY_MESSAGES.get(state, ''))}</b></div>"
    )


def _no_confidence(note: str | None, rules_mode: str) -> str:
    """The text for a missing confidence: why, in the diagnosis's own label, when the AI is in charge
    (`diagnosis.confidence_note`); in rules mode the LLM is simply not enabled, and the page says so."""
    return f"n/a - {note}" if note else rules_mode


def _dashboard_incident_card(incident: dict[str, Any]) -> str:
    severity = _severity(incident)
    stage = triage.pipeline_stage(incident)
    workload = incident.get("workload") or incident["fingerprint"]
    diagnosis = incident.get("diagnosis")
    cause = (
        narrative.CATEGORY_PLAIN.get(diagnosis, (diagnosis, ""))[0]
        if diagnosis
        else _no_cause_text(incident)
    )
    remediation = narrative.CATEGORY_PLAIN.get(diagnosis, ("", ""))[1] if diagnosis else ""
    # reasoning_confidence is the model's own, present only when the AI made the diagnosis. Printing a
    # number here regardless would mean inventing one. Without it the card says why (the AI is reasoning,
    # did not run, abstained); only in rules mode is the LLM simply not enabled.
    confidence = (
        f"{float(incident['reasoning_confidence']):.2f}"
        if incident.get("reasoning_confidence") is not None
        else _no_confidence(
            effective.confidence_note(
                incident.get("diagnosis_state"),
                incident.get("diagnosis_source"),
                incident.get("diagnosis_label"),
            ),
            "n/a (LLM reasoning not enabled)",
        )
    )
    detected = incident["detected_at"]
    pods = [incident["pod"]] if incident.get("pod") else []
    repeats = (
        f" &middot; {incident['signal_count']} signals"
        if incident.get("signal_count", 1) > 1
        else ""
    )

    meta = (
        f"<div><span>Incident ID</span><b>{_esc(str(incident['incident_id'])[:8])}{repeats}</b></div>"
        f"<div><span>Affected service</span><b>{_esc(workload)}</b></div>"
        f"<div><span>Detected</span><b>{_esc(_when(detected))}</b></div>"
        f"<div><span>Confidence</span><b>{_esc(confidence)}</b></div>"
    )
    links = (
        f"<a href='{_esc(triage.grafana_metrics_url(NAMESPACE, pods, detected))}' "
        "target='_blank' rel='noopener'>Metrics</a>"
        f"<a href='{_esc(triage.grafana_logs_url(NAMESPACE, pods, detected))}' "
        "target='_blank' rel='noopener'>Logs</a>"
        f"<a href='{_esc(triage.tempo_search_url(workload, detected))}' "
        "target='_blank' rel='noopener'>Traces</a>"
        f"<a href='/ui/incidents/{_esc(incident['incident_id'])}/workspace'>Investigate</a>"
        f"<a href='/ui/incidents/{_esc(incident['incident_id'])}'>Evidence table</a>"
    )
    approve = (
        f"<div class='dapprove'><a class='review' "
        f"href='/ui/incidents/{_esc(incident['incident_id'])}'>Review &amp; approve &rarr;</a></div>"
        if stage == "AWAITING APPROVAL"
        else ""
    )
    remediation_html = (
        f"<p class='drec'><strong>Recommended action:</strong> {_esc(remediation)}</p>"
        if remediation
        else ""
    )
    return (
        f"<div class='dincident glass glass-hover'>"
        f"<div class='dincident-top'><span class='dsev {severity}'>{severity}</span>"
        f"<h3>{_esc(workload)}</h3><span class='dstage'>{_esc(stage)}</span></div>"
        f"<div class='dmeta'>{meta}</div>"
        f"<p class='dcause'><strong>Probable root cause:</strong> {cause}</p>"
        f"{remediation_html}"
        f"<div class='dlinks'>{links}</div>{approve}</div>"
    )


def _dashboard_incidents_html(incidents: list[dict[str, Any]]) -> str:
    if not incidents:
        return (
            "<div class='empty-state glass'><div class='ok-badge'>&#10003;</div>"
            "<div>No active incidents &mdash; all monitored services are stable.</div></div>"
        )
    return "".join(_dashboard_incident_card(incident) for incident in incidents)


def _dashboard_service_card(
    name: str, metrics: dict[str, float], trend: list[float], alerts: list[dict[str, Any]]
) -> str:
    infrastructure = triage.is_infrastructure_service(name)
    state = "ok" if infrastructure else triage.service_state(name, metrics, alerts)
    level = {"ok": "", "warning": "warn", "degraded": "bad"}[state]
    label = (
        " <span style='color:var(--d-dim);font-size:11px;font-weight:400'>(test load)</span>"
        if infrastructure
        else ""
    )
    rows = [
        ("requests", f"{metrics.get('requests_per_second', 0):.2f}/s"),
        ("errors", f"{metrics.get('error_ratio', 0) * 100:.1f}%"),
        ("p95", f"{metrics.get('p95_seconds', 0) * 1000:.0f}ms"),
        ("cpu", f"{metrics.get('cpu_ratio', 0) * 100:.0f}%"),
        ("memory", f"{metrics.get('memory_ratio', 0) * 100:.0f}%"),
    ]
    metric_html = "".join(f"<span>{_esc(k)}</span><b>{_esc(v)}</b>" for k, v in rows)
    return (
        "<div class='dsvc glass glass-hover'><div class='dsvc-top'>"
        f"<span class='ddot {level}'></span><b>{_esc(name)}</b>{label}</div>"
        f"<div class='dsvc-metrics'>{metric_html}</div>"
        f"<div class='dsvc-spark'>{_area_chart(trend, width=210, height=34, chart_id=f'svc-{name}')}</div>"
        "</div>"
    )


def _dashboard_services_html(
    health: dict[str, dict[str, float]], trends: dict[str, list[float]], alerts: list[dict[str, Any]]
) -> str:
    if not health:
        return "<div class='empty-state glass'>No service metrics are being reported.</div>"
    cards = "".join(
        _dashboard_service_card(name, metrics, trends.get(name, []), alerts)
        for name, metrics in sorted(health.items())
    )
    return f"<div class='dsvc-grid'>{cards}</div>"


def _activity_timeline_html(rows: list[dict[str, Any]]) -> str:
    formatted = triage.format_activity(rows)
    if not formatted:
        return "<div class='empty-state glass'>No recent activity.</div>"
    last_index = len(formatted) - 1
    items = "".join(
        "<div class='tl-row'><div class='tl-dot-wrap'><span class='tl-dot'></span>"
        + ("" if index == last_index else "<span class='tl-line'></span>")
        + "</div><div>"
        f"<div class='tl-label'>{_esc(item['label'])}</div>"
        f"<div class='tl-meta'>{_esc(item['workload'] or '-')} &middot; {_esc(_when(item['at']))}</div>"
        "</div></div>"
        for index, item in enumerate(formatted)
    )
    return f"<div class='timeline glass'>{items}</div>"


def _dashboard_tools_html(workspace_href: str) -> str:
    return (
        "<div class='dtools'>"
        f"<a class='dtool glass glass-hover' href='{triage.GRAFANA_BASE}' target='_blank' rel='noopener'>"
        "<b>Grafana</b><span>Metrics, logs and traces</span></a>"
        f"<a class='dtool glass glass-hover' href='{triage.CHAOS_BASE}' target='_blank' rel='noopener'>"
        "<b>Chaos Mesh</b><span>Fault injection experiments</span></a>"
        "<a class='dtool glass glass-hover' href='/ui'><b>All incidents</b>"
        "<span>Full history with evidence</span></a>"
        "<a class='dtool glass glass-hover' href='/docs'><b>API docs</b><span>OpenAPI reference</span></a>"
        f"<a class='dtool glass glass-hover' href='{_esc(workspace_href)}'>"
        "<b>Investigation workspace</b><span>Node-graph pipeline view</span></a>"
        "</div>"
    )


def _dashboard_pods_html(pods: list[dict[str, Any]], error: str | None) -> str:
    if error:
        return (
            f"<div class='err' style='background:var(--d-glass);border-color:var(--d-bad);color:var(--d-fg)'>"
            f"Could not list pods in <code>{_esc(NAMESPACE)}</code>: {_esc(error)}</div>"
        )
    if not pods:
        return f"<div class='empty-state glass'>No pods in the {_esc(NAMESPACE)} namespace.</div>"
    rows = "".join(
        f"<tr><td class='mono'>{_esc(pod['name'])}</td>"
        f"<td>{_esc(pod['app'])}</td>"
        f"<td><i class='ddot {'' if pod['ready'] else 'bad'}' style='display:inline-block'></i> "
        f"{'Ready' if pod['ready'] else _esc(pod['reason'] or pod['phase'])}</td>"
        f"<td class='mono'>{_esc(pod['restarts'])}</td>"
        f"<td class='mono' style='color:var(--d-dim)'>{_esc(pod['node'])}</td>"
        f"<td class='mono' style='color:var(--d-dim)'>{_esc(pod['age'])}</td></tr>"
        for pod in pods
    )
    return (
        "<div class='glass' style='padding:6px 20px;overflow-x:auto'>"
        "<table style='width:100%;border-collapse:collapse;font-size:13px'>"
        "<thead><tr style='text-align:left;color:var(--d-dim);font-size:11px;"
        "text-transform:uppercase;letter-spacing:0.06em'>"
        "<th style='padding:12px 8px'>Pod</th><th>Workload</th><th>State</th>"
        "<th>Restarts</th><th>Node</th><th>Age</th></tr></thead>"
        f"<tbody>{rows}</tbody></table></div>"
    )


@router.get("/", response_class=HTMLResponse)
def home() -> HTMLResponse:
    prometheus = _prometheus_client()
    health = triage.service_health(prometheus, NAMESPACE)
    trends = triage.latency_trend(prometheus, NAMESPACE, minutes=10)
    raw_alerts = triage.active_alerts(prometheus, NAMESPACE)
    alerts = triage.actionable_alerts(raw_alerts)

    # Both cluster queries report failure as failure rather than as an
    # empty result -- a swallowed error here has twice before rendered
    # as a confident-looking "0/0", which is not a state that can exist.
    nodes: list = []
    nodes_error = None
    try:
        nodes = triage.node_status(core_v1())
    except Exception as error:
        nodes_error = f"{type(error).__name__}: {error}"

    pods: list = []
    pods_error = None
    try:
        pods = triage.workload_status(core_v1(), NAMESPACE)
    except Exception as error:
        pods_error = f"{type(error).__name__}: {error}"

    with db.get_connection() as conn:
        recent = repository.list_incidents(conn, limit=60)
        activity_rows = repository.list_recent_activity(conn, NAMESPACE, limit=12)

    grouped = triage.with_effective_diagnosis(triage.deduplicate_incidents(recent))
    active, past = triage.partition_incidents(grouped)

    state = triage.overall_state(health, pods, nodes, raw_alerts)
    healthy_services, total_services = triage.service_totals(health, raw_alerts)
    cpu_pct, mem_pct = triage.namespace_utilization(health)
    cpu_trend, mem_trend = triage.namespace_utilization_trend(prometheus, NAMESPACE)
    net_bps = triage.network_bandwidth_bps(prometheus, NAMESPACE)
    net_trend = triage.network_bandwidth_trend(prometheus, NAMESPACE)
    avg_response = triage.average_response_seconds(health)
    restarting = triage.restarting_pods_count(pods) if not pods_error else 0

    refreshed = datetime.datetime.now(datetime.timezone.utc).strftime("%H:%M:%S UTC")
    workspace_href = f"/ui/incidents/{active[0]['incident_id']}/workspace" if active else "/ui"

    body = (
        f"{_hero_html(state, refreshed)}"
        f"{_kpi_strip_html(len(active), healthy_services, total_services, cpu_pct, mem_pct, net_bps, len(alerts))}"
        f"{_live_monitoring_html(cpu_trend, mem_trend, net_trend, cpu_pct, mem_pct, net_bps, sum(1 for p in pods if p['ready']), len(pods), pods_error, sum(1 for n in nodes if n['ready']), len(nodes), nodes_error, restarting, avg_response)}"
        f"{_stability_banner_html(state)}"
        "<h2 class='dash-h'>Active incidents</h2>"
        f"{_dashboard_incidents_html(active)}"
        "<h2 class='dash-h'>Services overview</h2>"
        f"{_dashboard_services_html(health, trends, raw_alerts)}"
        "<h2 class='dash-h'>Pods</h2>"
        f"{_dashboard_pods_html(pods, pods_error)}"
        "<h2 class='dash-h'>Recent activity</h2>"
        f"{_activity_timeline_html(activity_rows)}"
        "<h2 class='dash-h'>Quick tools</h2>"
        f"{_dashboard_tools_html(workspace_href)}"
    )

    return HTMLResponse(
        theme.document(
            "IncidentGPT",
            f"<div class='dash'><div class='dash-wrap'>{body}</div></div>",
            active="console",
        )
    )


# --- incident investigation workspace --------------------------------

_LANES = (
    ("DETECT", 0),
    ("TELEMETRY", 520),
    ("CONTEXT", 780),
    ("CORRELATE", 1040),
    ("REASON", 1560),
    ("REMEDIATE", 2340),
)

_NODE_WIDTH = 206
_PAD = 44


def _wire(nodes: dict[str, Any], edges: list) -> str:
    """Bezier connectors between node edges.

    Drawn from the right edge of the source to the left edge of the
    target with horizontal control points, so a line leaves and enters
    each card along its own axis rather than cutting across it.
    """
    paths = []
    for source_id, target_id in edges:
        source, target = nodes.get(source_id), nodes.get(target_id)
        if not source or not target:
            continue
        x1 = source["x"] + _NODE_WIDTH + _PAD
        y1 = source["y"] + _PAD + 46
        x2 = target["x"] + _PAD
        y2 = target["y"] + _PAD + 46
        grip = max(48, (x2 - x1) * 0.5)
        # A connector is live only where evidence actually flowed: both
        # ends reached. Animating an edge into a stage that never ran
        # would show data moving where none did.
        live = source["status"] in {"complete", "abstained"} and target["status"] in {
            "complete",
            "abstained",
            "empty",
        }
        # A shadow stage (the LLM beside the pipeline, ADR-007) feeds nothing downstream: its wire
        # into a stage that is not itself shadow stays dark, or it would show the LLM feeding the
        # diagnosis when the diagnosis is the rules'.
        if source.get("shadow") and not target.get("shadow"):
            live = False
        paths.append(
            f"<path class='{'live' if live else ''}' "
            f"d='M {x1} {y1} C {x1 + grip} {y1}, {x2 - grip} {y2}, {x2} {y2}'/>"
        )
    return f"<svg class='wire'>{''.join(paths)}</svg>"


def _nodes_html(nodes: list) -> str:
    lanes = "".join(
        f"<div class='lane' style='left:{x + _PAD}px;top:14px'>{_esc(label)}</div>"
        for label, x in _LANES
    )
    cards = []
    for node in nodes:
        lines = "".join(f"<li>{_esc(line)}</li>" for line in node["lines"])
        classes = f"node {node['status']}" + (" current" if node["current"] else "")
        cards.append(
            f"<div class='{classes}' style='left:{node['x'] + _PAD}px;"
            f"top:{node['y'] + _PAD}px' title='{_esc(node['status'])}'>"
            f"<h3><i class='pin'></i>{_esc(node['title'])}</h3>"
            f"<ul>{lines}</ul></div>"
        )
    return lanes + "".join(cards)


def _panel(incident: dict[str, Any], story: dict[str, Any], plan: dict[str, Any], policy_decision: dict[str, Any]) -> str:
    scope = incident.get("scope") or {}
    correlation = incident.get("correlation_result") or {}
    verdict = story["verdict"]
    eff = effective.from_incident(incident)
    workload = scope.get("deployment") or incident["fingerprint"]
    detected = incident["detected_at"]
    pods = [scope["pod"]] if scope.get("pod") else []

    if verdict["decided"]:
        chip = "<span class='chip ok'>diagnosed</span>"
    elif eff.source == "ai" and eff.state == "pending":
        chip = "<span class='chip warn'>pending</span>"
    else:
        chip = "<span class='chip warn'>abstained</span>"
    findings = "".join(f"<li>{_esc(line)}</li>" for line in story["findings"][:6])
    against = "".join(
        f"<li class='against'>{_esc(line)}</li>" for line in story["contradictions"]
    )
    facts = {
        "Incident": str(incident["incident_id"])[:8],
        "Workload": workload,
        "Pod": scope.get("pod") or "-",
        "Node": scope.get("node") or "-",
        "Detected": _when(detected),
        "Stage": triage.pipeline_stage(incident),
        "Score": f"{float(correlation.get('top_score') or 0):.4f}",
        "Threshold": str(correlation.get("abstain_threshold") or "-"),
        "Pipeline": f"v{correlation.get('correlation_version') or '-'}",
        # Not a placeholder for a number we have: the confidence is the model's own, reported only when
        # the AI made the diagnosis; otherwise there is none to report and inventing one is not an option.
        # Without one the page says why (the AI is reasoning, did not run, abstained), and "LLM not enabled"
        # only in rules mode, where that is true.
        "reasoning_confidence": (
            f"{eff.confidence:.2f}"
            if eff.source == "ai" and eff.confidence is not None
            else _no_confidence(
                effective.confidence_note(eff.state, eff.source, eff.label), "n/a - LLM not enabled"
            )
        ),
    }
    if eff.label != effective.LABEL_RULES:
        facts["Diagnosis source"] = f"{eff.label} ({eff.model})" if eff.model else eff.label
    facts_html = "".join(
        f"<dt>{_esc(key)}</dt><dd>{_esc(value)}</dd>" for key, value in facts.items()
    )
    against_html = f"<h2>Does not fit</h2><ul>{against}</ul>" if against else ""

    return (
        "<div class='ws-panel'>"
        f"<h2>Result</h2>{chip}"
        f"<p class='ws-verdict'>{_esc(story['headline'])}</p>"
        f"<p class='ws-sub'>{_esc(verdict['summary'])}</p>"
        f"<h2>Evidence</h2><ul>{findings or '<li>No evidence extracted.</li>'}</ul>"
        f"{against_html}"
        f"<h2>Recommended</h2><p class='ws-sub'>{_esc(verdict['next_step'])}</p>"
        f"<div class='ws-remediation'>{_remediation_section(incident, plan, policy_decision)}</div>"
        "<h2>Investigate</h2><div class='ws-links'>"
        f"<a href='{_esc(triage.grafana_metrics_url(NAMESPACE, pods, detected))}' "
        "target='_blank' rel='noopener'>Metrics</a>"
        f"<a href='{_esc(triage.grafana_logs_url(NAMESPACE, pods, detected))}' "
        "target='_blank' rel='noopener'>Logs</a>"
        f"<a href='{_esc(triage.tempo_search_url(workload, detected))}' "
        "target='_blank' rel='noopener'>Traces</a>"
        f"<a href='{triage.CHAOS_BASE}' target='_blank' rel='noopener'>Chaos Mesh</a>"
        f"<a href='/ui/incidents/{_esc(incident['incident_id'])}'>Full evidence</a>"
        "<a href='/'>Triage board</a></div>"
        f"<h2>Provenance</h2><dl class='ws-kv'>{facts_html}</dl>"
        "</div>"
    )


@router.get("/ui/incidents/{incident_id}/workspace", response_class=HTMLResponse)
def investigation_workspace(incident_id: str) -> HTMLResponse:
    with db.get_connection() as conn:
        incident = repository.get_incident(conn, incident_id)
        if incident is None:
            raise HTTPException(status_code=404, detail="incident not found")
        plan, policy_decision, recent_attempts = _plan_and_policy(conn, incident)
        shadow = reasoning_repository.latest_shadow(conn, incident_id)

    graph = pipeline.build_graph(incident, recent_attempts=recent_attempts, shadow=shadow)
    nodes = {node["id"]: node for node in graph["nodes"]}
    story = narrative.summarise(
        incident.get("scope"),
        incident.get("evidence_summary"),
        incident.get("correlation_result"),
        effective.from_incident(incident),
    )
    workload = (incident.get("scope") or {}).get("deployment") or incident["fingerprint"]

    return HTMLResponse(
        theme.document(
            f"Investigation - {workload}",
            "<div class='ws'>"
            "<div class='ws-bar'><a href='/'>&larr; Console</a>"
            f"<h1>{_esc(workload)}</h1>"
            f"<span class='fp'>{_esc(incident['fingerprint'])}</span>"
            f"{theme.SIGNOUT_FORM}</div>"
            "<div class='ws-canvas'><div class='ws-inner'>"
            f"{_wire(nodes, graph['edges'])}{_nodes_html(graph['nodes'])}"
            "</div></div>"
            f"{_panel(incident, story, plan, policy_decision)}"
            "</div>",
            hud=False,
        )
    )
