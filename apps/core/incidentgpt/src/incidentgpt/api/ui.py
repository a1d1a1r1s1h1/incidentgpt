"""A thin read-only view over incidents.

Server-rendered HTML with no build step, no bundler and no separate
deployable -- it is reachable through the same port-forward as the API.
The design calls the frontend "thin"; this is the incident/diagnosis
half of it. The approval gate arrives with remediation in Phase 12.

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

from fastapi import APIRouter, HTTPException
from fastapi.responses import HTMLResponse

from kubernetes import client as k8s_client

from incidentgpt import db, narrative, triage
from incidentgpt.context.clients import PrometheusClient
from incidentgpt.detector import repository

router = APIRouter()

# Its own client rather than app.py's: app.py imports this module, so
# reaching back into it would be a circular import. The Kubernetes
# client reads the same already-loaded config either way.
_core_v1 = k8s_client.CoreV1Api()

_STYLE = """
:root {
  color-scheme: light dark;
  --bg: #fbfbfa; --fg: #1a1a19; --muted: #6b6b68; --line: #e3e3e0;
  --card: #ffffff; --accent: #2f5d50; --warn: #8a5a00; --ok: #3f7d55;
  --bad: #a33232;
  --mono: ui-monospace, SFMono-Regular, "SF Mono", Menlo, monospace;
}
@media (prefers-color-scheme: dark) {
  :root {
    --bg: #161614; --fg: #e8e8e4; --muted: #9a9a94; --line: #2e2e2b;
    --card: #1e1e1c; --accent: #7fb3a2; --warn: #d9a441; --ok: #6fbf87;
    --bad: #e07070;
  }
}
* { box-sizing: border-box; }
body { margin: 0; background: var(--bg); color: var(--fg);
  font: 14px/1.55 ui-sans-serif, system-ui, -apple-system, sans-serif; }
.wrap { max-width: 1100px; margin: 0 auto; padding: 32px 24px 64px; }
h1 { font-size: 20px; margin: 0 0 4px; letter-spacing: -0.01em; }
h2 { font-size: 12px; margin: 32px 0 10px; text-transform: uppercase;
  letter-spacing: 0.07em; color: var(--muted); font-weight: 600; }
.sub { color: var(--muted); margin: 0 0 28px; }
a { color: inherit; }
table { width: 100%; border-collapse: collapse; font-size: 13px; }
th { text-align: left; font-weight: 600; color: var(--muted); font-size: 11px;
  text-transform: uppercase; letter-spacing: 0.06em;
  padding: 0 12px 8px; border-bottom: 1px solid var(--line); }
td { padding: 9px 12px; border-bottom: 1px solid var(--line); vertical-align: top; }
tr:hover td { background: var(--card); }
.mono { font-family: var(--mono); font-size: 12px; }
.muted { color: var(--muted); }
.card { background: var(--card); border: 1px solid var(--line);
  border-radius: 8px; padding: 16px 18px; margin-bottom: 12px; }
.kv { display: grid; grid-template-columns: 170px 1fr; gap: 4px 16px;
  font-size: 13px; margin: 0; }
.kv dt { color: var(--muted); }
.kv dd { margin: 0; font-family: var(--mono); font-size: 12px; }
.pill { display: inline-block; padding: 2px 8px; border-radius: 999px;
  font-size: 11px; font-weight: 600; border: 1px solid var(--line); }
.pill.diag { color: var(--accent); border-color: var(--accent); }
.pill.abstain { color: var(--warn); border-color: var(--warn); }
.bar { position: relative; height: 6px; border-radius: 3px;
  background: var(--line); overflow: hidden; min-width: 90px; }
.bar > i { position: absolute; inset: 0 auto 0 0; background: var(--accent);
  border-radius: 3px; }
.threshold { color: var(--muted); font-size: 12px; margin-top: 10px; }
.sig { font-family: var(--mono); font-size: 11px; color: var(--muted); }
.empty { color: var(--muted); padding: 24px 0; }
.back { display: inline-block; margin-bottom: 18px; color: var(--muted);
  text-decoration: none; font-size: 13px; }
.back:hover { color: var(--fg); }
.grid { display: grid; gap: 12px; grid-template-columns: repeat(auto-fit, minmax(230px, 1fr)); }
.svc { background: var(--card); border: 1px solid var(--line); border-radius: 10px;
  padding: 14px 16px; }
.svc h3 { margin: 0 0 2px; font-size: 14px; }
.svc .metrics { display: grid; grid-template-columns: 1fr 1fr; gap: 2px 12px;
  margin-top: 10px; font-size: 12px; }
.svc .metrics span { color: var(--muted); }
.svc .metrics b { font-family: var(--mono); font-weight: 600; }
.dot { display: inline-block; width: 8px; height: 8px; border-radius: 50%;
  background: var(--ok); margin-right: 7px; vertical-align: 1px; }
.dot.warn { background: var(--warn); } .dot.bad { background: var(--bad); }
.banner { border-radius: 10px; padding: 14px 18px; margin-bottom: 20px;
  border: 1px solid var(--line); background: var(--card); }
.banner.ok { border-color: var(--ok); }
.banner.bad { border-color: var(--bad); }
.banner strong { font-size: 15px; }
.inc { display: block; background: var(--card); border: 1px solid var(--line);
  border-left: 3px solid var(--accent); border-radius: 8px; padding: 14px 16px;
  margin-bottom: 10px; text-decoration: none; }
.inc:hover { border-color: var(--accent); }
.inc.abstained { border-left-color: var(--warn); }
.inc h3 { margin: 0 0 4px; font-size: 14px; font-weight: 600; }
.inc p { margin: 0; color: var(--muted); font-size: 13px; }
.tools { display: flex; flex-wrap: wrap; gap: 10px; }
.tool { flex: 1 1 200px; background: var(--card); border: 1px solid var(--line);
  border-radius: 8px; padding: 12px 14px; text-decoration: none; }
.tool:hover { border-color: var(--accent); }
.tool b { display: block; font-size: 13px; }
.tool span { color: var(--muted); font-size: 12px; }
.spark { display: block; margin-top: 8px; }
.lines td { padding: 6px 12px; }
"""


def _esc(value: Any) -> str:
    return html.escape("" if value is None else str(value))


def _page(title: str, body: str) -> HTMLResponse:
    return HTMLResponse(
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<title>{_esc(title)}</title><style>{_STYLE}</style></head>"
        f"<body><div class='wrap'>{body}</div></body></html>"
    )


def _when(value: Any) -> str:
    if isinstance(value, datetime.datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S UTC")
    return _esc(value)


def _verdict(score: Any, diagnosis: Any) -> str:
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
        incidents = repository.list_incidents(conn, limit=limit)

    if not incidents:
        rows = "<tr><td colspan='6' class='empty'>No incidents recorded yet.</td></tr>"
    else:
        rows = "".join(
            "<tr>"
            f"<td class='mono'>{_when(item['detected_at'])}</td>"
            f"<td><a href='/ui/incidents/{_esc(item['incident_id'])}'>"
            f"{_esc(item['workload'] or '-')}</a>"
            f"<div class='sig'>{_esc(item['fingerprint'])}</div></td>"
            f"<td>{_verdict(item['top_score'], item['diagnosis'])}</td>"
            f"<td class='mono'>{_esc(item['enrichment_ticks'])}</td>"
            f"<td class='mono'>{_esc(item['pipeline_version'] or '-')}</td>"
            f"<td class='mono muted'>{_esc(item['status'])}</td>"
            "</tr>"
            for item in incidents
        )

    body = (
        "<h1>Incidents</h1>"
        "<p class='sub'>Deterministic correlation only &mdash; no LLM and no "
        "retrieval are involved in these diagnoses yet.</p>"
        "<table><thead><tr>"
        "<th>Detected</th><th>Workload</th><th>Diagnosis</th>"
        "<th>Ticks</th><th>Pipeline</th><th>Status</th>"
        f"</tr></thead><tbody>{rows}</tbody></table>"
    )
    return _page("IncidentGPT - incidents", body)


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


@router.get("/ui/incidents/{incident_id}", response_class=HTMLResponse)
def incident_detail(incident_id: str) -> HTMLResponse:
    with db.get_connection() as conn:
        incident = repository.get_incident(conn, incident_id)
    if incident is None:
        raise HTTPException(status_code=404, detail="incident not found")

    scope = incident.get("scope") or {}
    correlation = incident.get("correlation_result") or {}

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
        f"<p class='sub'>{_verdict(correlation.get('top_score'), correlation.get('top_category'))}</p>"
        f"<div class='card'><dl class='kv'>{facts_html}</dl></div>"
        "<h2>Ranked hypotheses</h2>"
        f"{_hypotheses_table(correlation)}"
        "<h2>Evidence summary</h2>"
        f"{_evidence_table(incident.get('evidence_summary') or {})}"
    )
    return _page(f"Incident - {title}", body)


# --- triage home -----------------------------------------------------

NAMESPACE = os.environ.get("DEMO_NAMESPACE", "demo")
PROMETHEUS_URL = os.environ.get(
    "PROMETHEUS_URL", "http://kps-kube-prometheus-stack-prometheus.monitoring:9090"
)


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


def _severity(metrics: dict[str, float]) -> str:
    if metrics.get("error_ratio", 0) > 0.05:
        return "bad"
    if metrics.get("memory_ratio", 0) > 0.9 or metrics.get("cpu_ratio", 0) > 0.9:
        return "warn"
    if metrics.get("p95_seconds", 0) > 0.5:
        return "warn"
    return ""


def _service_cards(
    health: dict[str, dict[str, float]], trends: dict[str, list[float]]
) -> str:
    if not health:
        return "<p class='empty'>No service metrics are being reported.</p>"
    cards = []
    for name, metrics in sorted(health.items()):
        rows = [
            ("requests", f"{metrics.get('requests_per_second', 0):.2f}/s"),
            ("errors", f"{metrics.get('error_ratio', 0) * 100:.1f}%"),
            ("p95", f"{metrics.get('p95_seconds', 0) * 1000:.0f}ms"),
            ("cpu", f"{metrics.get('cpu_ratio', 0) * 100:.0f}%"),
            ("memory", f"{metrics.get('memory_ratio', 0) * 100:.0f}%"),
        ]
        metric_html = "".join(
            f"<span>{_esc(label)}</span><b>{_esc(value)}</b>" for label, value in rows
        )
        cards.append(
            f"<div class='svc'><h3><i class='dot {_severity(metrics)}'></i>"
            f"{_esc(name)}</h3>"
            f"<div class='metrics'>{metric_html}</div>"
            f"{_sparkline(trends.get(name, []))}</div>"
        )
    return f"<div class='grid'>{''.join(cards)}</div>"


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


@router.get("/", response_class=HTMLResponse)
def home() -> HTMLResponse:
    prometheus = PrometheusClient(PROMETHEUS_URL)
    health = triage.service_health(prometheus, NAMESPACE)
    trends = triage.latency_trend(prometheus, NAMESPACE)
    alerts = triage.active_alerts(prometheus, NAMESPACE)
    pods = triage.workload_status(_core_v1, NAMESPACE)
    nodes = triage.node_status(_core_v1)

    with db.get_connection() as conn:
        incidents = repository.list_incidents(conn, limit=6)

    unhealthy = [pod for pod in pods if not pod["ready"]]
    if alerts or unhealthy:
        trouble = ", ".join(
            sorted({alert["job"] for alert in alerts} | {pod["app"] for pod in unhealthy})
        )
        banner = (
            "<div class='banner bad'><strong>Something is wrong right now</strong>"
            f"<div class='muted'>{len(alerts)} firing alert(s), {len(unhealthy)} pod(s) "
            f"not ready &mdash; {_esc(trouble)}</div></div>"
        )
    else:
        banner = (
            "<div class='banner ok'><strong>All services healthy</strong>"
            f"<div class='muted'>{len(pods)} pods ready across "
            f"{sum(1 for node in nodes if node['ready'])} of {len(nodes)} nodes"
            "</div></div>"
        )

    alert_html = ""
    if alerts:
        rows = "".join(
            f"<tr><td><strong>{_esc(alert['name'])}</strong></td>"
            f"<td class='mono'>{_esc(alert['job'])}</td>"
            f"<td class='mono muted'>{_esc(alert['family'])}</td></tr>"
            for alert in alerts
        )
        alert_html = (
            f"<h2>Firing alerts</h2><table class='lines'><tbody>{rows}</tbody></table>"
        )

    pod_rows = "".join(
        f"<tr><td class='mono'>{_esc(pod['name'])}</td>"
        f"<td><i class='dot {'' if pod['ready'] else 'bad'}'></i>"
        f"{'Ready' if pod['ready'] else _esc(pod['reason'] or pod['phase'])}</td>"
        f"<td class='mono'>{_esc(pod['restarts'])}</td></tr>"
        for pod in pods
    ) or "<tr><td colspan='3' class='empty'>No pods found.</td></tr>"

    tools = (
        f"<a class='tool' href='{triage.GRAFANA_BASE}' target='_blank' rel='noopener'>"
        "<b>Grafana</b><span>Metrics, logs and traces</span></a>"
        f"<a class='tool' href='{triage.CHAOS_BASE}' target='_blank' rel='noopener'>"
        "<b>Chaos Mesh</b><span>Fault injection experiments</span></a>"
        "<a class='tool' href='/ui'><b>All incidents</b>"
        "<span>Full history with evidence</span></a>"
        "<a class='tool' href='/docs'><b>API</b><span>OpenAPI reference</span></a>"
    )

    body = (
        "<h1>IncidentGPT</h1>"
        f"<p class='sub'>Live view of the <code>{_esc(NAMESPACE)}</code> namespace.</p>"
        f"{banner}"
        "<h2>Services</h2>"
        f"{_service_cards(health, trends)}"
        f"{alert_html}"
        "<h2>Recent incidents</h2>"
        f"{_incident_cards(incidents)}"
        "<h2>Pods</h2>"
        "<table><thead><tr><th>Pod</th><th>State</th><th>Restarts</th></tr></thead>"
        f"<tbody>{pod_rows}</tbody></table>"
        "<h2>Tools</h2>"
        f"<div class='tools'>{tools}</div>"
    )
    return _page("IncidentGPT", body)
