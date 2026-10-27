"""Cases as files (ADR-011): a generated, read-only export of what the database holds.

The database is where cases live and where they are reviewed. These files exist so a person can read and
discuss a case, so the demo has something to open, and so a snapshot can be kept in git if wanted. They are
regenerated from the database, marked as generated, and never read back: editing one changes nothing.

The front matter follows the runbooks' (`failure_category`, `source_type`), so the existing loader can read the
files if anyone ever points it at them; the "generated" comment follows the front matter for the same reason.
Only structured fields are written, each cleaned and capped: no raw logs, environment variables or tokens.
"""
from __future__ import annotations

import pathlib

import psycopg

from incidentgpt.memory import cases, recall, repository

GENERATED_NOTE = "<!-- generated from the database, do not edit -->"


def _text(value: object, limit: int = cases.MAX_TEXT) -> str:
    return cases.sanitize_text(value, limit=limit)


def render_case(item: recall.RecalledCase) -> str:
    case = item.case
    category = case.diagnosed_as or cases.UNDIAGNOSED
    diagnosed = f"{_text(category)} ({case.diagnosis_source}" + (f", {_text(case.model)}" if case.model else "") + ")"
    if case.time_to_first_diagnosis_s is not None:
        diagnosed += f" after {case.time_to_first_diagnosis_s:.0f} s"
    acted = f"{_text(case.action or 'none')}, outcome {_text(case.outcome)}"
    if case.time_to_resolution_s is not None:
        acted += f", resolved in {case.time_to_resolution_s:.0f} s"

    lines = [
        "---",
        f"failure_category: {_text(category, 60)}",
        "source_type: incident_case",
        "generated: true",
        f"case_id: {_text(case.case_id, 80)}",
        f"outcome: {_text(case.outcome, 40)}",
        f"concluded_at: {case.concluded_at.isoformat()}",
        f"confirmation: {_text(item.confirmation, 40)}",
        "---",
        "",
        GENERATED_NOTE,
        "",
        f"# {_text(case.summary)}",
        "",
        "## What happened",
        "",
        f"- Workload: {_text(case.namespace, 80)}/{_text(case.workload, 80)}",
        f"- Detected: {case.detected_at.isoformat()}",
        f"- Diagnosed as: {diagnosed}",
        f"- Action: {acted}",
        "",
        "## Evidence",
        "",
        *([f"- {_text(name, 60)}: {_text(value)}" for name, value in sorted(case.evidence_digest.items())] or ["- (none recorded)"]),
        "",
        "## Timeline",
        "",
        *[f"- {_text(entry.get('at'), 40)} {_text(entry.get('type'), 60)}" for entry in case.timeline],
        "",
        "## Review",
        "",
        f"- Confirmation: {_text(item.confirmation, 40)}" + (f" (as {_text(item.confirmed_as, 60)})" if item.confirmed_as else ""),
        f"- Reviewed: {'yes' if item.reviewed else 'no'}",
        f"- Disputed: {'DISPUTED: ' + _text(item.dispute_reason or 'no reason given', 200) if item.disputed else 'no'}",
    ]
    if item.lesson:
        status = "reviewed" if item.reviewed else "unreviewed"
        lines.append(f"- Lesson ({status}): {_text(item.lesson, 500)}")
    return "\n".join(lines) + "\n"


def path_for(item: recall.RecalledCase, out_dir: pathlib.Path) -> pathlib.Path:
    case = item.case
    category = _text(case.diagnosed_as or cases.UNDIAGNOSED, 60).replace("/", "_")
    name = f"{case.concluded_at:%Y-%m-%d}-{case.incident_id[:8]}-{case.source_event_id}.md"
    return out_dir / category / name


def export_all(conn: psycopg.Connection, out_dir: pathlib.Path) -> int:
    """Write every case. Returns how many files were written. Idempotent: the same database gives the same
    files; a file for a case that no longer exists is never deleted, because cases are never deleted."""
    written = 0
    for row in repository.all_cases(conn):
        item = recall.recalled_from_row(row)
        path = path_for(item, out_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(render_case(item), encoding="utf-8", newline="\n")
        written += 1
    return written
