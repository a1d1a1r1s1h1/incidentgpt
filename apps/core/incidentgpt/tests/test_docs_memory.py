"""The incident memory is documented where an operator will look, and the ADRs record what changed (ADR-011).

The decisions that differ from the approved text of ADR-010 and ADR-011 were found while building. They are
written into the ADRs as amendments, so the record says what the system does and why, not what was first
planned.
"""
from __future__ import annotations

import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[4]


def read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8")


def test_adr011_records_its_amendments():
    adr = read("docs/adr/011-incident-memory.md")
    assert "## Amendments" in adr
    for heading in (
        "Amendment 1: one case per concluding attempt, not per incident",
        "Amendment 2: the seen-before line is read with the page",
        "Amendment 3: the average time to resolve, not the median",
        "Amendment 4: reconciling, and how a failing write is retried",
        "Amendment 5: trial and replay records state the case library",
    ):
        assert heading in adr, heading


def test_adr010_records_what_it_gained_while_being_built():
    adr = read("docs/adr/010-ai-makes-the-diagnosis.md")
    assert "## Amendments" in adr
    assert "rules (AI did not run)" in adr and "not_run" in adr
    assert "diagnosis_fallback" in adr


def test_running_locally_documents_the_memory():
    doc = read("docs/running-locally.md")
    for text in ("scripts/backfill_cases.py", "scripts/cases.py", "scripts/export_cases.py", "no switch", "as-of"):
        assert text in doc, text


def test_the_runbook_explains_the_seen_before_line_and_why_it_may_be_empty():
    runbook = read("docs/milestones/m2-demo-runbook.md")
    assert "Seen before" in runbook
    assert "approved and verified" in runbook


def test_readme_says_the_incident_folder_is_generated():
    readme = read("README.md")
    assert "knowledge/incidents/" in readme and "generated" in readme
