"""The console's single visual theme: a dark sci-fi operations HUD.

One stylesheet for every screen (home, incident list, incident detail,
the investigation workspace and the login terminal). It replaces three
separate ones: a light/dark-adaptive theme that turned the incident pages
white, a dark glass theme for home, and the workspace's own colours. It
also fixes the "white frame": the home page never reset the browser's
default 8px <body> margin or gave <body> a background, so its dark panel
floated inside a light border.

Design rules, because each one has a reason:

- Always dark. `color-scheme: dark` and no `prefers-color-scheme` branch,
  so no screen ever turns white.
- No network dependencies. System fonts only (Bahnschrift gives the
  industrial look on Windows) and no CDN, so the console renders offline
  in a demo room.
- The existing class names and CSS variable names are kept, so the page
  markup in ui.py did not have to change to be re-skinned. The legacy
  `--bg/--card/...` and the dashboard's `--d-*` variables are aliases of
  the new tokens.
- Text colours are held to WCAG AA contrast on the surfaces they sit on
  (test_theme.py checks it), because the charter audits the approval
  interface in Sprint 5.
- All motion stops under `prefers-reduced-motion`.
"""
from __future__ import annotations

import html

THEME_CSS = r"""
:root {
  color-scheme: dark;
  --void: #03050b; --void-2: #060b16; --panel-solid: #0a1426;
  --panel: rgba(10,20,38,0.78); --panel-strong: rgba(13,26,48,0.92);
  --line: rgba(63,230,255,0.16); --line-soft: rgba(63,230,255,0.08);
  --line-strong: rgba(63,230,255,0.5);
  --fg: #e8f6ff; --muted: #9bb3c9; --dim: #7a93ad;
  --cyan: #3fe6ff; --cyan-soft: rgba(63,230,255,0.13);
  --violet: #a98bff; --magenta: #ff5ce1;
  --ok: #3dffa8; --warn: #ffc24d; --bad: #ff5c7a;
  --mono: "Cascadia Mono", "JetBrains Mono", Consolas, ui-monospace, monospace;
  --sans: "Bahnschrift", "Rajdhani", "Segoe UI Variable Display", "Segoe UI", system-ui, sans-serif;
  --brackets:
    linear-gradient(var(--cyan), var(--cyan)) top left / 11px 1px no-repeat,
    linear-gradient(var(--cyan), var(--cyan)) top left / 1px 11px no-repeat,
    linear-gradient(var(--cyan), var(--cyan)) bottom right / 11px 1px no-repeat,
    linear-gradient(var(--cyan), var(--cyan)) bottom right / 1px 11px no-repeat;
  --fill: linear-gradient(180deg, rgba(14,29,52,0.82), rgba(6,13,27,0.88));
  /* older pages */
  --bg: var(--void-2); --card: var(--panel); --accent: var(--cyan);
  /* the dashboard's names */
  --d-bg-0: var(--void); --d-bg-1: var(--void-2); --d-fg: var(--fg);
  --d-muted: var(--muted); --d-dim: var(--dim);
  --d-line: var(--line); --d-line-soft: var(--line-soft);
  --d-glass: var(--panel); --d-glass-strong: var(--panel-strong);
  --d-accent: var(--cyan); --d-accent-soft: var(--cyan-soft);
  --d-ok: var(--ok); --d-warn: var(--warn); --d-bad: var(--bad);
  --d-mono: var(--mono); --d-sans: var(--sans);
}

/* base ------------------------------------------------------------- */
html, body { margin: 0; background: var(--void); }
* { box-sizing: border-box; }
body { min-height: 100vh; color: var(--fg); font: 14px/1.55 var(--sans);
  background:
    radial-gradient(1200px 700px at 6% -12%, rgba(120,80,255,0.17), transparent 60%),
    radial-gradient(1000px 640px at 102% 0%, rgba(30,190,255,0.13), transparent 58%),
    radial-gradient(900px 600px at 50% 125%, rgba(0,255,190,0.07), transparent 60%),
    var(--void);
  background-attachment: fixed; -webkit-font-smoothing: antialiased; }
body.has-hud { padding-top: 52px; }
body::before { content: ""; position: fixed; inset: 0; pointer-events: none; z-index: 0;
  background-image:
    linear-gradient(var(--line-soft) 1px, transparent 1px),
    linear-gradient(90deg, var(--line-soft) 1px, transparent 1px);
  background-size: 56px 56px;
  -webkit-mask-image: radial-gradient(ellipse at 50% 25%, #000 15%, transparent 72%);
  mask-image: radial-gradient(ellipse at 50% 25%, #000 15%, transparent 72%); opacity: 0.6; }
body::after { content: ""; position: fixed; inset: 0; pointer-events: none; z-index: 100;
  background: repeating-linear-gradient(0deg, rgba(160,230,255,0.028) 0 1px, transparent 1px 3px); }
::selection { background: rgba(63,230,255,0.3); color: #fff; }
a { color: inherit; }
:focus-visible { outline: 2px solid var(--cyan); outline-offset: 2px; }
* { scrollbar-width: thin; scrollbar-color: rgba(63,230,255,0.35) transparent; }
::-webkit-scrollbar { width: 9px; height: 9px; }
::-webkit-scrollbar-thumb { background: rgba(63,230,255,0.3); border-radius: 0; }
::-webkit-scrollbar-track { background: transparent; }
@keyframes beacon { 0%, 100% { opacity: 1; } 50% { opacity: 0.35; } }
@keyframes sweep { to { transform: translateX(1800px); } }
@keyframes spin { to { transform: rotate(360deg); } }
@keyframes scan { 0% { top: -4px; } 100% { top: 100%; } }
@keyframes blink { 50% { opacity: 0; } }

/* HUD bar ---------------------------------------------------------- */
.hud { position: fixed; top: 0; left: 0; right: 0; height: 52px; z-index: 60;
  display: flex; align-items: center; gap: 22px; padding: 0 22px;
  background: linear-gradient(180deg, rgba(4,10,22,0.94), rgba(4,10,22,0.8));
  backdrop-filter: blur(14px); -webkit-backdrop-filter: blur(14px);
  border-bottom: 1px solid var(--line);
  box-shadow: 0 12px 30px -20px rgba(63,230,255,0.45); }
.hud::after { content: ""; position: absolute; left: 0; right: 0; bottom: -1px; height: 1px;
  background: linear-gradient(90deg, transparent, var(--cyan), transparent); opacity: 0.6; }
.hud .brand { display: flex; align-items: center; gap: 11px; text-decoration: none; color: var(--fg); }
.hud .brand b { font-size: 14px; letter-spacing: 0.28em; font-weight: 700; }
.hud .brand i { color: var(--cyan); font-style: normal; }
.reticle { position: relative; width: 20px; height: 20px; border-radius: 50%;
  border: 1px solid var(--cyan); flex: none;
  box-shadow: 0 0 12px rgba(63,230,255,0.5), inset 0 0 8px rgba(63,230,255,0.3); }
.reticle::before { content: ""; position: absolute; inset: 5px; border-radius: 50%;
  background: var(--cyan); box-shadow: 0 0 8px var(--cyan); animation: beacon 2.4s ease-in-out infinite; }
.reticle::after { content: ""; position: absolute; left: -5px; right: -5px; top: 50%; height: 1px;
  background: linear-gradient(90deg, var(--cyan) 0 4px, transparent 4px calc(100% - 4px), var(--cyan) calc(100% - 4px)); }
.hud nav { display: flex; gap: 4px; margin-left: 10px; }
.hud nav a { padding: 6px 14px; font-size: 11px; letter-spacing: 0.2em; text-transform: uppercase;
  text-decoration: none; color: var(--muted); border: 1px solid transparent;
  transition: color .18s, border-color .18s, background .18s; }
.hud nav a:hover { color: var(--fg); border-color: var(--line); }
.hud nav a.on { color: var(--cyan); border-color: var(--line-strong); background: var(--cyan-soft); }
.hud-right { margin-left: auto; display: flex; align-items: center; gap: 16px; }
.link-state { display: flex; align-items: center; gap: 8px; font: 10px var(--mono);
  letter-spacing: 0.2em; color: var(--ok); }
.link-state i { width: 6px; height: 6px; border-radius: 50%; background: var(--ok);
  box-shadow: 0 0 8px var(--ok); animation: beacon 2.4s ease-in-out infinite; }
.signout-form { margin: 0; }
.signout { font: 11px var(--sans); letter-spacing: 0.2em; text-transform: uppercase; cursor: pointer;
  padding: 7px 14px; color: var(--fg); background: transparent; border: 1px solid var(--line-strong);
  transition: background .18s, border-color .18s, color .18s; }
.signout:hover { background: rgba(255,92,122,0.12); border-color: var(--bad); color: var(--bad); }

/* headings ---------------------------------------------------------- */
h1 { font-size: 21px; margin: 0 0 4px; letter-spacing: 0.12em; text-transform: uppercase;
  font-weight: 700; text-shadow: 0 0 22px rgba(63,230,255,0.35); }
h2 { display: flex; align-items: center; gap: 12px; font-size: 11px; margin: 34px 0 12px;
  text-transform: uppercase; letter-spacing: 0.24em; color: var(--cyan); font-weight: 700; }
h2::before { content: ""; width: 6px; height: 6px; flex: none; background: var(--cyan);
  box-shadow: 0 0 9px var(--cyan); }
h2::after { content: ""; flex: 1; height: 1px;
  background: linear-gradient(90deg, var(--line-strong), transparent); }
.sub { color: var(--muted); margin: 0 0 28px; }
.mono { font-family: var(--mono); font-size: 12px; }
.muted { color: var(--muted); }
.wrap a:not([class]) { color: var(--cyan); text-decoration: underline;
  text-decoration-color: rgba(63,230,255,0.4); text-underline-offset: 3px; }
.wrap a:not([class]):hover { text-decoration-color: var(--cyan); }
.wrap { position: relative; z-index: 1; max-width: 1100px; margin: 0 auto; padding: 32px 24px 64px; }

/* panels ------------------------------------------------------------- */
.card, .svc, .inc, .tool, .icard, .banner, .glass, .stat {
  position: relative; background: var(--brackets), var(--fill);
  border: 1px solid var(--line); border-radius: 2px;
  box-shadow: 0 0 0 1px rgba(0,0,0,0.45), 0 18px 40px -22px rgba(0,0,0,0.85),
    inset 0 1px 0 rgba(120,220,255,0.06); }
.glass { backdrop-filter: blur(10px); -webkit-backdrop-filter: blur(10px); overflow: hidden; }
.card { padding: 16px 18px; margin-bottom: 12px; }
.inc:hover, .tool:hover, .glass-hover:hover, .icard .links a:hover, .svc:hover {
  border-color: var(--line-strong);
  box-shadow: 0 0 0 1px rgba(0,0,0,0.45), 0 0 26px -6px rgba(63,230,255,0.45),
    inset 0 1px 0 rgba(120,220,255,0.1); }
.glass-hover { transition: border-color .22s ease, box-shadow .22s ease, transform .22s ease; }
.glass-hover:hover { transform: translateY(-2px); }
.kv { display: grid; grid-template-columns: 170px 1fr; gap: 4px 16px; font-size: 13px; margin: 0; }
.kv dt { color: var(--dim); text-transform: uppercase; letter-spacing: 0.1em; font-size: 11px; padding-top: 2px; }
.kv dd { margin: 0; font-family: var(--mono); font-size: 12px; }
.err { border-left: 3px solid var(--bad); padding: 10px 14px; background: rgba(255,92,122,0.08);
  font-size: 13px; }
.denied { margin-top: 10px; padding: 10px 12px; border: 1px solid var(--bad);
  background: rgba(255,92,122,0.07); font-size: 12px; }
.denied ul { margin: 6px 0 0; padding-left: 18px; }
.note { color: var(--muted); font-size: 12px; margin: 8px 0 0; }
.empty { color: var(--muted); padding: 24px 0; }
.back { display: inline-block; margin-bottom: 18px; color: var(--muted); text-decoration: none;
  font-size: 12px; letter-spacing: 0.14em; text-transform: uppercase; }
.back:hover { color: var(--cyan); }

/* tables -------------------------------------------------------------- */
table { width: 100%; border-collapse: collapse; font-size: 13px; }
th { text-align: left; font-weight: 600; color: var(--dim); font-size: 10.5px;
  text-transform: uppercase; letter-spacing: 0.16em; padding: 0 12px 9px;
  border-bottom: 1px solid var(--line); }
td { padding: 9px 12px; border-bottom: 1px solid var(--line-soft); vertical-align: top; }
tr:hover td { background: var(--cyan-soft); }
.lines td { padding: 6px 12px; }
.resolved { font-size: 12px; } .resolved td { padding: 6px 12px; }
.sig { font-family: var(--mono); font-size: 11px; color: var(--muted); }
.threshold { color: var(--muted); font-size: 12px; margin-top: 10px; }

/* chips, bars, dots ----------------------------------------------------- */
.pill { display: inline-block; padding: 2px 9px; font-size: 10.5px; font-weight: 700;
  letter-spacing: 0.12em; text-transform: uppercase; border: 1px solid var(--line-strong); }
.pill.diag { color: var(--cyan); border-color: var(--cyan); background: var(--cyan-soft); }
.pill.abstain { color: var(--warn); border-color: var(--warn); background: rgba(255,194,77,0.08); }
.bar { position: relative; height: 6px; background: rgba(63,230,255,0.1); overflow: hidden;
  min-width: 90px; border: 1px solid var(--line-soft); }
.bar > i { position: absolute; inset: 0 auto 0 0;
  background: linear-gradient(90deg, var(--cyan), var(--violet)); box-shadow: 0 0 10px var(--cyan); }
.dot { display: inline-block; width: 8px; height: 8px; border-radius: 50%; background: var(--ok);
  box-shadow: 0 0 8px var(--ok); margin-right: 7px; vertical-align: 1px; }
.dot.warn { background: var(--warn); box-shadow: 0 0 8px var(--warn); }
.dot.bad { background: var(--bad); box-shadow: 0 0 8px var(--bad); }
.sev { display: inline-block; padding: 1px 8px; font-size: 10px; font-weight: 700;
  letter-spacing: 0.12em; border: 1px solid currentColor; }
.sev.CRITICAL { color: var(--bad); } .sev.DEGRADED { color: var(--warn); } .sev.INFO { color: var(--muted); }
.stage { font-family: var(--mono); font-size: 10px; letter-spacing: 0.1em; color: var(--cyan);
  border: 1px solid var(--line-strong); padding: 1px 7px; background: var(--cyan-soft); }
.chip { display: inline-block; font-size: 10px; font-weight: 700; letter-spacing: 0.12em;
  padding: 3px 10px; border: 1px solid currentColor; text-transform: uppercase; }
.chip.ok { color: var(--ok); } .chip.warn { color: var(--warn); }

/* older pages: services, incidents, banners, stats ------------------------- */
.grid { display: grid; gap: 12px; grid-template-columns: repeat(auto-fit, minmax(230px, 1fr)); }
.svc { padding: 14px 16px; }
.svc h3 { margin: 0 0 2px; font-size: 14px; letter-spacing: 0.06em; }
.svc .metrics { display: grid; grid-template-columns: 1fr 1fr; gap: 2px 12px; margin-top: 10px; font-size: 12px; }
.svc .metrics span { color: var(--dim); }
.svc .metrics b { font-family: var(--mono); font-weight: 600; }
.spark { display: block; margin-top: 8px; color: var(--cyan); }
.banner { padding: 14px 18px; margin-bottom: 20px; }
.banner.ok { border-color: var(--ok); } .banner.bad { border-color: var(--bad); }
.banner strong { font-size: 15px; letter-spacing: 0.06em; }
.inc { display: block; border-left: 3px solid var(--cyan); padding: 14px 16px; margin-bottom: 10px;
  text-decoration: none; transition: border-color .2s, box-shadow .2s; }
.inc.abstained { border-left-color: var(--warn); }
.inc h3 { margin: 0 0 4px; font-size: 14px; font-weight: 600; letter-spacing: 0.05em; }
.inc p { margin: 0; color: var(--muted); font-size: 13px; }
.tools { display: flex; flex-wrap: wrap; gap: 10px; }
.tool { flex: 1 1 200px; padding: 12px 14px; text-decoration: none; }
.tool b { display: block; font-size: 13px; letter-spacing: 0.06em; }
.tool span { color: var(--dim); font-size: 12px; }
.state { display: flex; align-items: baseline; gap: 14px; flex-wrap: wrap; margin-bottom: 6px; }
.state b { font-size: 26px; letter-spacing: 0.06em; }
.state.HEALTHY b { color: var(--ok); text-shadow: 0 0 18px rgba(61,255,168,0.45); }
.state.DEGRADED b { color: var(--warn); } .state.CRITICAL b { color: var(--bad); }
.state .when { color: var(--dim); font-size: 12px; font-family: var(--mono); }
.stats { display: grid; gap: 10px; margin: 14px 0 0; grid-template-columns: repeat(auto-fit, minmax(120px, 1fr)); }
.stat { padding: 10px 12px; }
.stat b { display: block; font-family: var(--mono); font-size: 17px; }
.stat span { color: var(--dim); font-size: 10.5px; text-transform: uppercase; letter-spacing: 0.12em; }
.stat.bad b { color: var(--bad); } .stat.warn b { color: var(--warn); }
.icard { border-left: 3px solid var(--bad); padding: 14px 16px; margin-bottom: 10px; }
.icard.DEGRADED { border-left-color: var(--warn); } .icard.INFO { border-left-color: var(--muted); }
.icard .top { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; margin-bottom: 8px; }
.icard .top h3 { margin: 0; font-size: 15px; letter-spacing: 0.06em; }
.icard .id { font-family: var(--mono); font-size: 11px; color: var(--dim); }
.icard .cause { font-size: 14px; margin: 0 0 6px; }
.icard ul { margin: 6px 0 0; padding-left: 18px; color: var(--muted); font-size: 12px; }
.icard .links { margin-top: 12px; display: flex; gap: 8px; flex-wrap: wrap; }
.icard .links a { font-size: 11px; text-decoration: none; padding: 5px 12px; letter-spacing: 0.1em;
  text-transform: uppercase; border: 1px solid var(--line); background: transparent; }

/* approval controls --------------------------------------------------------- */
.approve { margin-top: 12px; display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
input, button, select, textarea { font: inherit; }
.approve input, .field input { color: var(--fg); background: rgba(2,8,18,0.85);
  border: 1px solid var(--line); border-bottom-color: var(--line-strong); border-radius: 0; }
.approve input { font-size: 12px; padding: 6px 10px; width: 150px; font-family: var(--mono); }
.approve input:focus, .field input:focus { outline: none; border-color: var(--cyan);
  box-shadow: 0 0 0 1px var(--cyan), 0 0 18px -4px rgba(63,230,255,0.6); }
.approve button { font-size: 11px; letter-spacing: 0.16em; text-transform: uppercase; padding: 7px 16px;
  border: 1px solid var(--cyan); background: var(--cyan-soft); color: var(--fg); cursor: pointer;
  border-radius: 0; transition: background .18s, box-shadow .18s; }
.approve button:hover { background: rgba(63,230,255,0.24); box-shadow: 0 0 18px -4px rgba(63,230,255,0.7); }
.approve button.reject { border-color: var(--bad); background: rgba(255,92,122,0.1); color: var(--bad); }
.approve button.reject:hover { background: rgba(255,92,122,0.2); box-shadow: 0 0 18px -4px rgba(255,92,122,0.7); }
.approve a.review { font-size: 11px; letter-spacing: 0.16em; text-transform: uppercase; text-decoration: none;
  padding: 7px 16px; border: 1px solid var(--cyan); color: var(--cyan); }

/* investigation workspace --------------------------------------------------- */
.ws { position: fixed; inset: 0; color: var(--fg); overflow: hidden; z-index: 1; }
.ws-bar { position: absolute; top: 0; left: 0; right: 0; height: 56px; z-index: 5;
  display: flex; align-items: center; gap: 16px; padding: 0 20px;
  background: linear-gradient(180deg, rgba(4,10,22,0.94), rgba(4,10,22,0.8));
  backdrop-filter: blur(14px); border-bottom: 1px solid var(--line);
  box-shadow: 0 12px 30px -20px rgba(63,230,255,0.45); }
.ws-bar a { color: var(--muted); text-decoration: none; font-size: 11px; letter-spacing: 0.18em; text-transform: uppercase; }
.ws-bar a:hover { color: var(--cyan); }
.ws-bar h1 { font-size: 14px; margin: 0; }
.ws-bar .fp { font-family: var(--mono); font-size: 11px; color: var(--dim); }
.ws-bar .signout-form { margin-left: auto; }
.ws-canvas { position: absolute; inset: 56px 420px 0 0; overflow: auto; }
.ws-inner { position: relative; width: 3800px; height: 840px; }
.wire { position: absolute; inset: 0; width: 100%; height: 100%; pointer-events: none; overflow: visible; }
.wire path { fill: none; stroke: rgba(63,230,255,0.2); stroke-width: 1.2; }
.wire path.live { stroke: rgba(63,230,255,0.85); stroke-width: 1.6; stroke-dasharray: 5 7;
  filter: drop-shadow(0 0 4px rgba(63,230,255,0.7)); animation: flow 1.4s linear infinite; }
@keyframes flow { to { stroke-dashoffset: -24; } }
.node { position: absolute; width: 206px; padding: 12px 14px; color: var(--fg);
  background: var(--brackets), var(--fill); border: 1px solid var(--line); border-radius: 2px;
  box-shadow: 0 10px 30px rgba(0,0,0,0.55); transition: border-color .18s ease, box-shadow .18s ease; }
.node:hover { border-color: var(--line-strong); box-shadow: 0 0 28px -6px rgba(63,230,255,0.5), 0 14px 40px rgba(0,0,0,0.6); }
.node h3 { margin: 0 0 8px; font-size: 12px; font-weight: 700; letter-spacing: 0.1em; text-transform: uppercase;
  display: flex; align-items: center; gap: 8px; }
.node ul { margin: 0; padding: 0; list-style: none; }
.node li { font-family: var(--mono); font-size: 10.5px; line-height: 1.65; color: var(--muted);
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.node .pin { width: 7px; height: 7px; border-radius: 50%; flex: none; background: var(--dim); }
.node.complete .pin { background: var(--ok); box-shadow: 0 0 9px var(--ok); }
.node.abstained .pin { background: var(--warn); box-shadow: 0 0 9px var(--warn); }
.node.pending { opacity: 0.66; }
.node.unavailable { opacity: 0.5; border-style: dashed; }
.node.current { border-color: var(--cyan);
  box-shadow: 0 0 0 1px rgba(63,230,255,0.35), 0 0 38px rgba(63,230,255,0.32), 0 14px 40px rgba(0,0,0,0.6); }
.node.current::after { content: ""; position: absolute; inset: -1px; pointer-events: none;
  animation: pulse 2.6s ease-in-out infinite; box-shadow: 0 0 0 0 rgba(63,230,255,0.4); }
@keyframes pulse { 50% { box-shadow: 0 0 0 8px rgba(63,230,255,0); } }
.lane { position: absolute; font-size: 10px; letter-spacing: 0.24em; color: var(--dim); text-transform: uppercase; }
.ws-panel { position: absolute; top: 56px; right: 0; bottom: 0; width: 420px; overflow: auto; padding: 22px; z-index: 4;
  background: linear-gradient(180deg, rgba(7,15,30,0.9), rgba(4,9,20,0.94)); backdrop-filter: blur(18px);
  border-left: 1px solid var(--line); }
.ws-panel h2 { margin: 22px 0 10px; } .ws-panel h2:first-child { margin-top: 0; }
.ws-verdict { font-size: 19px; line-height: 1.35; margin: 8px 0 6px; letter-spacing: 0.02em; }
.ws-sub { color: var(--muted); font-size: 13px; margin: 0 0 14px; line-height: 1.55; }
.ws-panel ul { margin: 0; padding-left: 17px; }
.ws-panel li { font-size: 12.5px; line-height: 1.65; color: var(--fg); margin-bottom: 3px; }
.ws-panel li.against { color: #ff9db0; }
.ws-kv { display: grid; grid-template-columns: 132px 1fr; gap: 5px 12px; font-size: 12px; margin: 0; }
.ws-kv dt { color: var(--dim); text-transform: uppercase; letter-spacing: 0.1em; font-size: 10.5px; padding-top: 2px; }
.ws-kv dd { margin: 0; font-family: var(--mono); font-size: 11.5px; color: var(--fg); overflow-wrap: anywhere; }
.ws-links { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
.ws-links a { display: block; text-align: center; font-size: 11px; letter-spacing: 0.12em; text-transform: uppercase;
  text-decoration: none; color: var(--fg); padding: 9px; border: 1px solid var(--line); background: rgba(63,230,255,0.03);
  transition: border-color .18s ease, background .18s ease; }
.ws-links a:hover { border-color: var(--cyan); background: var(--cyan-soft); }
.ws-remediation { margin-top: 4px; }
.ws-remediation p { font-size: 12.5px; color: var(--fg); margin: 6px 0; }
.ws-remediation code { font-family: var(--mono); }
.ws-note { color: var(--dim); font-size: 11.5px; line-height: 1.6; margin-top: 9px; }

/* home: the operations dashboard ---------------------------------------------- */
.dash { position: relative; z-index: 1; min-height: 100vh; color: var(--fg); }
.dash-wrap { position: relative; max-width: 1360px; margin: 0 auto; padding: 32px 28px 72px; }
.dash h2.dash-h { margin: 38px 0 14px; }
.hero { position: relative; display: flex; align-items: flex-start; justify-content: space-between;
  gap: 24px; flex-wrap: wrap; padding: 26px 28px; }
.hero::after { content: ""; position: absolute; top: 0; bottom: 0; left: -140px; width: 140px; pointer-events: none;
  background: linear-gradient(90deg, transparent, rgba(63,230,255,0.1), transparent); animation: sweep 8s linear infinite; }
.hero-title { display: flex; align-items: center; gap: 14px; }
.hero-title h1 { margin: 0; font-size: 28px; letter-spacing: 0.16em; font-weight: 700;
  background: linear-gradient(90deg, #e8f6ff 5%, #3fe6ff 55%, #a98bff 100%);
  -webkit-background-clip: text; background-clip: text; color: transparent; text-shadow: none; }
.hero-sub { margin: 4px 0 0; color: var(--muted); font-size: 12px; letter-spacing: 0.2em; text-transform: uppercase; }
.pulse-dot { position: relative; width: 10px; height: 10px; border-radius: 50%; flex: none; }
.pulse-dot.HEALTHY { background: var(--ok); box-shadow: 0 0 12px 1px var(--ok); }
.pulse-dot.DEGRADED { background: var(--warn); box-shadow: 0 0 12px 1px var(--warn); }
.pulse-dot.CRITICAL { background: var(--bad); box-shadow: 0 0 12px 1px var(--bad); }
.pulse-dot::after { content: ""; position: absolute; inset: -7px; border-radius: 50%;
  border: 1.5px solid currentColor; opacity: 0; animation: dash-pulse 2.2s ease-out infinite; }
.pulse-dot.HEALTHY::after { color: var(--ok); } .pulse-dot.DEGRADED::after { color: var(--warn); }
.pulse-dot.CRITICAL::after { color: var(--bad); }
@keyframes dash-pulse { 0% { transform: scale(0.5); opacity: 0.7; } 100% { transform: scale(1.9); opacity: 0; } }
.hero-status { display: flex; flex-direction: column; align-items: flex-end; gap: 8px; text-align: right; }
.status-badge { display: inline-flex; align-items: center; gap: 8px; padding: 7px 18px; font-size: 12px;
  font-weight: 800; letter-spacing: 0.22em; border: 1px solid currentColor; }
.status-badge.HEALTHY { color: var(--ok); background: rgba(61,255,168,0.08); }
.status-badge.DEGRADED { color: var(--warn); background: rgba(255,194,77,0.08); }
.status-badge.CRITICAL { color: var(--bad); background: rgba(255,92,122,0.08); }
.status-msg { font-size: 13px; color: var(--fg); max-width: 340px; }
.status-time { font-family: var(--mono); font-size: 11px; color: var(--dim); letter-spacing: 0.08em; }
.kpi-grid { display: grid; gap: 14px; grid-template-columns: repeat(6, 1fr); margin-top: 18px; }
.kpi { padding: 16px 18px; display: flex; flex-direction: column; gap: 8px; min-width: 0; }
.kpi .kpi-top { display: flex; align-items: center; justify-content: space-between; }
.kpi span.kpi-label { font-size: 10.5px; text-transform: uppercase; letter-spacing: 0.16em; color: var(--dim); font-weight: 700; }
.kpi b.kpi-value { font-family: var(--mono); font-size: 26px; font-weight: 600; line-height: 1;
  text-shadow: 0 0 18px rgba(63,230,255,0.3); }
.kpi .kpi-value.warn { color: var(--warn); } .kpi .kpi-value.bad { color: var(--bad); } .kpi .kpi-value.ok { color: var(--ok); }
.kpi-chip { width: 26px; height: 26px; display: flex; align-items: center; justify-content: center;
  background: var(--cyan-soft); color: var(--cyan); flex: none; border: 1px solid var(--line); }
.mon-grid { display: grid; gap: 14px; grid-template-columns: repeat(3, 1fr); }
.mon-card { padding: 16px 18px 10px; }
.mon-head { display: flex; align-items: baseline; justify-content: space-between; margin-bottom: 6px; }
.mon-head span { font-size: 10.5px; text-transform: uppercase; letter-spacing: 0.16em; color: var(--dim); font-weight: 700; }
.mon-head b { font-family: var(--mono); font-size: 19px; color: var(--cyan); }
.mon-chart { display: block; margin-top: 4px; color: var(--cyan); filter: drop-shadow(0 0 5px rgba(63,230,255,0.45)); }
.mon-facts { display: grid; gap: 14px; grid-template-columns: repeat(4, 1fr); margin-top: 14px; }
.fact { padding: 14px 16px; }
.fact span { display: block; font-size: 10.5px; text-transform: uppercase; letter-spacing: 0.14em; color: var(--dim); font-weight: 700; margin-bottom: 6px; }
.fact b { font-family: var(--mono); font-size: 19px; }
.fact b.warn { color: var(--warn); } .fact b.bad { color: var(--bad); }
.stability { display: flex; align-items: center; gap: 12px; padding: 14px 20px; margin: 18px 0 0; }
.stability b { font-size: 12.5px; font-weight: 700; letter-spacing: 0.1em; text-transform: uppercase; }
.stability.HEALTHY { border-color: rgba(61,255,168,0.4); }
.stability.DEGRADED { border-color: rgba(255,194,77,0.45); }
.stability.CRITICAL { border-color: rgba(255,92,122,0.5); }
.stability .dot-ring { width: 8px; height: 8px; border-radius: 50%; flex: none; }
.stability.HEALTHY .dot-ring { background: var(--ok); box-shadow: 0 0 8px var(--ok); }
.stability.DEGRADED .dot-ring { background: var(--warn); box-shadow: 0 0 8px var(--warn); }
.stability.CRITICAL .dot-ring { background: var(--bad); box-shadow: 0 0 8px var(--bad); }
.dincident { padding: 18px 20px; margin-bottom: 14px; }
.dincident-top { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; margin-bottom: 10px; }
.dsev { font-size: 10px; font-weight: 800; letter-spacing: 0.16em; padding: 3px 10px; border: 1px solid currentColor; }
.dsev.CRITICAL { color: var(--bad); } .dsev.DEGRADED { color: var(--warn); } .dsev.INFO { color: var(--dim); }
.dincident-top h3 { margin: 0; font-size: 15.5px; font-weight: 600; letter-spacing: 0.06em; }
.dstage { margin-left: auto; font-family: var(--mono); font-size: 10px; letter-spacing: 0.12em; color: var(--cyan);
  border: 1px solid var(--line-strong); padding: 3px 9px; background: var(--cyan-soft); }
.dmeta { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 10px 18px; margin-bottom: 12px;
  padding: 12px 14px; background: rgba(63,230,255,0.03); border: 1px solid var(--line-soft); }
.dmeta div span { display: block; font-size: 9.5px; text-transform: uppercase; letter-spacing: 0.16em; color: var(--dim); margin-bottom: 3px; }
.dmeta div b { font-family: var(--mono); font-size: 12.5px; font-weight: 600; color: var(--fg); }
.dincident .dcause { font-size: 14px; margin: 0 0 6px; line-height: 1.5; }
.dincident .drec { font-size: 12.5px; color: var(--muted); margin: 0 0 12px; }
.dincident .drec strong { color: var(--fg); }
.dlinks { display: flex; gap: 8px; flex-wrap: wrap; }
.dlinks a { font-size: 11px; letter-spacing: 0.12em; text-transform: uppercase; text-decoration: none; padding: 6px 13px;
  border: 1px solid var(--line); color: var(--muted); transition: border-color .18s, color .18s, background .18s; }
.dlinks a:hover { border-color: var(--cyan); color: var(--fg); background: var(--cyan-soft); }
.dapprove { margin-top: 12px; }
.dapprove a.review { display: inline-block; font-size: 11px; font-weight: 700; letter-spacing: 0.16em; text-transform: uppercase;
  text-decoration: none; padding: 8px 16px; color: #02060d; background: linear-gradient(90deg, var(--cyan), var(--violet)); }
.empty-state { padding: 40px 24px; text-align: center; color: var(--muted); font-size: 14px; letter-spacing: 0.04em; }
.empty-state .ok-badge { display: inline-flex; margin-bottom: 10px; width: 36px; height: 36px; align-items: center;
  justify-content: center; border: 1px solid var(--ok); background: rgba(61,255,168,0.1); color: var(--ok); font-size: 17px;
  box-shadow: 0 0 18px -2px rgba(61,255,168,0.5); }
.dsvc-grid { display: grid; gap: 14px; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); }
.dsvc { padding: 16px 18px; }
.dsvc-top { display: flex; align-items: center; gap: 8px; margin-bottom: 12px; }
.dsvc-top b { font-size: 14.5px; font-weight: 600; letter-spacing: 0.08em; text-transform: uppercase; }
.ddot { width: 8px; height: 8px; border-radius: 50%; flex: none; background: var(--ok); box-shadow: 0 0 8px 1px var(--ok); }
.ddot.warn { background: var(--warn); box-shadow: 0 0 8px 1px var(--warn); }
.ddot.bad { background: var(--bad); box-shadow: 0 0 8px 1px var(--bad); }
.dsvc-metrics { display: grid; grid-template-columns: 1fr 1fr; gap: 4px 14px; font-size: 12px; margin-bottom: 8px; }
.dsvc-metrics span { color: var(--dim); } .dsvc-metrics b { font-family: var(--mono); color: var(--fg); }
.dsvc-spark { color: var(--cyan); display: block; margin-top: 6px; filter: drop-shadow(0 0 4px rgba(63,230,255,0.4)); }
.timeline { padding: 8px 22px 18px; }
.tl-row { display: flex; gap: 14px; padding: 12px 0; border-bottom: 1px solid var(--line-soft); }
.tl-row:last-child { border-bottom: none; }
.tl-dot-wrap { display: flex; flex-direction: column; align-items: center; flex: none; padding-top: 3px; }
.tl-dot { width: 8px; height: 8px; border-radius: 50%; background: var(--cyan); box-shadow: 0 0 9px 1px var(--cyan); }
.tl-line { width: 1px; flex: 1; background: var(--line); margin-top: 4px; }
.tl-label { font-size: 13px; font-weight: 500; letter-spacing: 0.03em; }
.tl-meta { font-size: 11.5px; color: var(--dim); margin-top: 2px; font-family: var(--mono); }
.dtools { display: grid; gap: 12px; grid-template-columns: repeat(auto-fit, minmax(190px, 1fr)); }
.dtool { padding: 14px 16px; text-decoration: none; display: flex; flex-direction: column; gap: 3px; }
.dtool b { font-size: 13px; font-weight: 600; color: var(--fg); letter-spacing: 0.1em; text-transform: uppercase; }
.dtool span { font-size: 11.5px; color: var(--dim); }

/* the login terminal ------------------------------------------------------------ */
.gate { position: relative; z-index: 1; min-height: 100vh; display: grid; place-items: center; padding: 24px; }
.terminal { position: relative; width: min(440px, 100%); padding: 34px 34px 26px; overflow: hidden;
  background: var(--brackets), linear-gradient(180deg, rgba(10,22,42,0.92), rgba(4,10,21,0.96));
  border: 1px solid var(--line-strong);
  box-shadow: 0 0 0 1px rgba(0,0,0,0.5), 0 0 70px -12px rgba(63,230,255,0.4), 0 40px 80px -30px #000; }
.terminal::before { content: ""; position: absolute; left: 0; right: 0; top: -4px; height: 3px; pointer-events: none;
  background: linear-gradient(90deg, transparent, rgba(63,230,255,0.55), transparent);
  animation: scan 5s linear infinite; }
.sigil { position: relative; width: 88px; height: 88px; margin: 0 auto 18px; border-radius: 50%;
  border: 1px solid var(--line-strong); box-shadow: 0 0 30px rgba(63,230,255,0.3), inset 0 0 22px rgba(63,230,255,0.2); }
.sigil::before { content: ""; position: absolute; inset: 7px; border-radius: 50%;
  border: 2px solid transparent; border-top-color: var(--cyan); border-right-color: var(--violet);
  animation: spin 3.2s linear infinite; }
.sigil::after { content: ""; position: absolute; inset: 30px; border-radius: 50%; background: var(--cyan);
  box-shadow: 0 0 22px var(--cyan); animation: beacon 2.4s ease-in-out infinite; }
.terminal h1 { text-align: center; font-size: 22px; letter-spacing: 0.3em; margin: 0 0 6px; padding-left: 0.3em; }
.terminal h1 i { color: var(--cyan); font-style: normal; }
.terminal .tag { text-align: center; color: var(--muted); font: 10.5px var(--mono); letter-spacing: 0.26em; margin: 0 0 22px; }
.link-line { display: flex; align-items: center; gap: 9px; font: 10.5px var(--mono); letter-spacing: 0.16em; color: var(--dim);
  margin: 0 0 20px; padding: 8px 12px; border: 1px solid var(--line-soft); background: rgba(63,230,255,0.03); }
.link-line i { width: 6px; height: 6px; border-radius: 50%; background: var(--cyan); box-shadow: 0 0 8px var(--cyan); flex: none; }
.link-line em { font-style: normal; animation: blink 1.1s steps(1) infinite; color: var(--cyan); }
.field { display: block; margin: 0 0 16px; }
.field label { display: block; margin-bottom: 6px; font-size: 10.5px; letter-spacing: 0.22em; text-transform: uppercase; color: var(--cyan); }
.field input { width: 100%; padding: 12px 14px; font: 14px var(--mono); }
.btn-primary { width: 100%; margin-top: 6px; padding: 13px 16px; cursor: pointer; font: 700 12px var(--sans);
  letter-spacing: 0.34em; text-transform: uppercase; color: var(--fg); border-radius: 0;
  background: linear-gradient(90deg, rgba(63,230,255,0.2), rgba(169,139,255,0.2));
  border: 1px solid var(--cyan); transition: box-shadow .2s, background .2s; }
.btn-primary:hover:not(:disabled) { background: linear-gradient(90deg, rgba(63,230,255,0.32), rgba(169,139,255,0.32));
  box-shadow: 0 0 28px -4px rgba(63,230,255,0.7); }
.btn-primary:disabled { opacity: 0.45; cursor: not-allowed; }
.alert { display: flex; flex-direction: column; gap: 3px; margin: 0 0 18px; padding: 11px 14px; font-size: 13px;
  color: var(--fg); border: 1px solid var(--bad); border-left-width: 3px; background: rgba(255,92,122,0.09); }
.alert b { color: var(--bad); font-size: 11px; letter-spacing: 0.22em; }
.alert.warn { border-color: var(--warn); background: rgba(255,194,77,0.08); }
.alert.warn b { color: var(--warn); }
.terminal .foot { margin: 20px 0 0; text-align: center; font: 10px var(--mono); letter-spacing: 0.18em; color: var(--dim); }

/* small screens ------------------------------------------------------------------ */
@media (max-width: 980px) {
  .kpi-grid { grid-template-columns: repeat(3, 1fr); }
  .mon-grid { grid-template-columns: 1fr; }
  .mon-facts { grid-template-columns: repeat(2, 1fr); }
  .hud nav a { padding: 6px 9px; }
}
@media (max-width: 640px) {
  .kpi-grid { grid-template-columns: repeat(2, 1fr); }
  .hero { flex-direction: column; } .hero-status { align-items: flex-start; text-align: left; }
  .hud { gap: 10px; padding: 0 12px; } .hud .brand b { letter-spacing: 0.12em; }
  .link-state { display: none; } .kv { grid-template-columns: 1fr; }
  .terminal { padding: 26px 20px 22px; }
}

@media (prefers-reduced-motion: reduce) {
  *, *::before, *::after { animation: none !important; transition: none !important; }
}
"""

_NAV = (
    ("console", "/", "Console"),
    ("incidents", "/ui", "Incidents"),
    ("api", "/docs", "API"),
)

SIGNOUT_FORM = (
    "<form method='post' action='/logout' class='signout-form'>"
    "<button class='signout' type='submit'>Sign out</button></form>"
)


def esc(value: object) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def hud_html(active: str = "") -> str:
    """The top bar: brand, navigation, session state and sign-out."""
    links = ""
    for key, href, label in _NAV:
        current = " class='on' aria-current='page'" if key == active else ""
        links += f"<a href='{href}'{current}>{label}</a>"
    return (
        "<header class='hud'>"
        "<a class='brand' href='/'><span class='reticle' aria-hidden='true'></span>"
        "<b>INCIDENT<i>//</i>GPT</b></a>"
        f"<nav aria-label='Primary'>{links}</nav>"
        "<div class='hud-right'><span class='link-state'><i></i>SECURE LINK</span>"
        f"{SIGNOUT_FORM}</div></header>"
    )


def document(title: str, body: str, *, active: str = "", hud: bool = True) -> str:
    """A complete themed page. `hud=False` is for full-screen views: the
    workspace carries its own bar and the login terminal has none."""
    bar = hud_html(active) if hud else ""
    return (
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        '<meta name="color-scheme" content="dark">'
        '<meta name="theme-color" content="#03050b">'
        f"<title>{esc(title)}</title><style>{THEME_CSS}</style></head>"
        f"<body class='{'has-hud' if hud else 'no-hud'}'>{bar}{body}</body></html>"
    )


def login_document(
    *,
    next_path: str,
    error: str | None = None,
    username: str = "",
    configured: bool = True,
) -> str:
    """The sign-in terminal. Attributes are double-quoted throughout; every
    echoed value is escaped, and the password is never echoed at all."""
    if not configured:
        notice = (
            '<div class="alert warn" role="alert"><b>CONSOLE LOCKED</b>'
            "<span>Console login is not configured on this server.</span></div>"
        )
    elif error:
        notice = f'<div class="alert" role="alert"><b>ACCESS DENIED</b><span>{esc(error)}</span></div>'
    else:
        notice = ""
    status = (
        "LINK SECURE &mdash; AWAITING OPERATOR"
        if configured
        else "LINK LOCKED &mdash; NO OPERATOR CONFIGURED"
    )
    disabled = "" if configured else " disabled"
    form = (
        '<form method="post" action="/login" autocomplete="on">'
        f'<input type="hidden" name="next" value="{esc(next_path)}">'
        '<div class="field"><label for="username">Operator ID</label>'
        f'<input id="username" name="username" type="text" value="{esc(username)}" '
        'autocomplete="username" autocapitalize="none" spellcheck="false" required autofocus></div>'
        '<div class="field"><label for="password">Access key</label>'
        '<input id="password" name="password" type="password" '
        'autocomplete="current-password" required></div>'
        f'<button class="btn-primary" type="submit"{disabled}>Authenticate</button></form>'
    )
    body = (
        '<main class="gate"><section class="terminal" aria-labelledby="gate-title">'
        '<div class="sigil" aria-hidden="true"></div>'
        '<h1 id="gate-title">INCIDENT<i>//</i>GPT</h1>'
        '<p class="tag">OPERATIONS CONSOLE // RESTRICTED ACCESS</p>'
        f'<p class="link-line"><i></i><span>{status}</span><em>_</em></p>'
        f"{notice}{form}"
        '<p class="foot">AUTHORISED OPERATORS ONLY</p></section></main>'
    )
    return document("Sign in - IncidentGPT", body, hud=False)
