"""Exporting cases as files, and the three commands (ADR-011).

The database is where cases live. The files under knowledge/incidents/ are a generated, read-only export for
review, the demo and an optional snapshot in git: marked as generated, loadable by the runbook loader, free of
anything that looks like a secret. The scripts are thin wrappers, run here against the scratch database.
"""
from __future__ import annotations

import contextlib
import importlib.util
import pathlib
import re

import pytest
from incidentgpt.memory import export
from incidentgpt.rag.corpus import parse_frontmatter
from test_case_context import recalled
from test_memory_recall import concluded
from test_memory_service import add_incident, verified_trail

ROOT = pathlib.Path(__file__).resolve().parents[4]
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
SECRET_LIKE = [re.compile(pattern, re.I) for pattern in (r"[A-Za-z0-9_-]{32,}", r"Bearer ", r"sk-", r"password")]


def load_script(name):
    spec = importlib.util.spec_from_file_location(f"script_{name}", ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def connect_to(conn):
    return lambda url: contextlib.nullcontext(conn)


# --- rendering (no database) -----------------------------------------------------------------------


def test_render_case_marks_generated_and_has_no_secrets():
    text = export.render_case(recalled(case_id="11111111-2222-4333-8444-555555555555:5"))
    assert "generated from the database, do not edit" in text
    assert "generated: true" in text and "source_type: incident_case" in text
    assert "failure_category: memory_exhaustion" in text
    scannable = UUID.sub("", text)
    for pattern in SECRET_LIKE:
        assert not pattern.search(scannable), pattern.pattern


def test_the_front_matter_is_loadable_by_the_runbook_loader():
    fields, body = parse_frontmatter(export.render_case(recalled()))
    assert fields["failure_category"] == "memory_exhaustion"
    assert fields["source_type"] == "incident_case"
    assert body.lstrip().startswith("<!--")


def test_a_lesson_is_shown_with_its_review_status():
    assert "unreviewed" in export.render_case(recalled(lesson="Raise the limit.", reviewed=False))
    reviewed = export.render_case(recalled(lesson="Raise the limit.", reviewed=True))
    assert "Raise the limit." in reviewed and "unreviewed" not in reviewed


def test_a_disputed_case_says_so():
    text = export.render_case(recalled(disputed=True, dispute_reason="wrong workload"))
    assert "DISPUTED" in text and "wrong workload" in text


# --- the files and the scripts (Postgres) ----------------------------------------------------------


@pytest.mark.db
def test_export_paths(scratch_db, tmp_path):
    _, a = concluded(scratch_db, days=0)
    _, b = concluded(scratch_db, days=1, category="cpu_throttling", action="scale_replicas")
    assert export.export_all(scratch_db, tmp_path) == 2
    memory_file = next((tmp_path / "memory_exhaustion").glob("2026-10-01-*.md"))
    assert memory_file.name.endswith(f"-{a.source_event_id}.md")
    assert next((tmp_path / "cpu_throttling").glob("2026-10-02-*.md")).name.endswith(f"-{b.source_event_id}.md")
    first = memory_file.read_text(encoding="utf-8")
    assert export.export_all(scratch_db, tmp_path) == 2  # regenerated, not duplicated
    assert memory_file.read_text(encoding="utf-8") == first
    assert len(list(tmp_path.rglob("*.md"))) == 2


@pytest.mark.db
def test_backfill_reports_count(scratch_db, capsys):
    for _ in range(2):
        incident_id = add_incident(scratch_db)
        verified_trail(scratch_db, incident_id)
    scratch_db.commit()
    backfill = load_script("backfill_cases")
    assert backfill.main(["--database-url", "unused"], connect=connect_to(scratch_db)) == 0
    assert "wrote 2 case(s)" in capsys.readouterr().out
    assert scratch_db.execute("SELECT count(*) FROM incident_cases").fetchone()[0] == 2
    assert backfill.main(["--database-url", "unused"], connect=connect_to(scratch_db)) == 0
    assert "wrote 0 case(s)" in capsys.readouterr().out


@pytest.mark.db
def test_the_cases_script_confirms_and_names_who(scratch_db, capsys):
    incident_id, record = concluded(scratch_db, days=0)
    cases_script = load_script("cases")
    code = cases_script.main(
        ["confirm", record.case_id, "memory_exhaustion", "--actor", "sam", "--ground-truth", "--database-url", "x"],
        connect=connect_to(scratch_db),
    )
    assert code == 0
    row = scratch_db.execute(
        "SELECT confirmed_as, confirmation FROM incident_cases WHERE case_id = %s", (record.case_id,)
    ).fetchone()
    assert row == ("memory_exhaustion", "ground_truth")
    actor = scratch_db.execute(
        "SELECT actor_id FROM incident_events WHERE incident_id = %s AND event_type = 'case_confirmed'", (incident_id,)
    ).fetchone()
    assert actor == ("sam",)


@pytest.mark.db
def test_the_cases_script_says_when_the_case_does_not_exist(scratch_db, capsys):
    cases_script = load_script("cases")
    code = cases_script.main(
        ["review", "no-such-case", "--actor", "sam", "--database-url", "x"], connect=connect_to(scratch_db)
    )
    assert code == 1 and "no-such-case" in capsys.readouterr().err


@pytest.mark.db
def test_the_export_script_writes_files(scratch_db, tmp_path, capsys):
    concluded(scratch_db, days=0)
    script = load_script("export_cases")
    assert script.main(["--out", str(tmp_path), "--database-url", "x"], connect=connect_to(scratch_db)) == 0
    assert "wrote 1 file(s)" in capsys.readouterr().out
    assert len(list(tmp_path.rglob("*.md"))) == 1
