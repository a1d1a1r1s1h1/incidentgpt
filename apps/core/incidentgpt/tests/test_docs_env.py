"""The AI-diagnosis switches are documented where an operator will look (ADR-010).

A setting nobody can find is a switch nobody can flip in a hurry. The kill switch in particular has to be
written down where the demo is run from, and the launcher has to set both knobs the worker needs, because the
worker refuses to start if they disagree.
"""
from __future__ import annotations

import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[4]


def read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8")


def test_every_diagnosis_env_var_is_documented():
    doc = read("docs/running-locally.md")
    assert "INCIDENTGPT_DIAGNOSIS_MODE" in doc
    row = next(line for line in doc.splitlines() if line.startswith("| `INCIDENTGPT_REASONING`"))
    assert "`shadow`" in row and "`ai`" in row
    mode_row = next(line for line in doc.splitlines() if line.startswith("| `INCIDENTGPT_DIAGNOSIS_MODE`"))
    assert "`rules`" in mode_row and "`ai`" in mode_row


def test_the_documentation_says_how_core_is_switched_and_what_a_label_means():
    doc = read("docs/running-locally.md")
    assert "kubectl -n incidentgpt set env deploy/incidentgpt-core INCIDENTGPT_DIAGNOSIS_MODE=ai" in doc
    for label in ("rules (AI unavailable)", "rules (AI answer ungrounded)", "rules (AI did not run)"):
        assert label in doc, label


def test_the_worker_launcher_can_start_ai_mode_with_both_settings():
    script = read("scripts/hosted/shadow-worker.ps1")
    assert "[ValidateSet('shadow', 'ai')]" in script
    assert "INCIDENTGPT_DIAGNOSIS_MODE" in script
    assert "INCIDENTGPT_REASONING" in script


def test_the_runbook_documents_the_kill_switch():
    runbook = read("docs/milestones/m2-demo-runbook.md")
    assert "AI-diagnosis mode" in runbook
    assert "INCIDENTGPT_DIAGNOSIS_MODE=rules" in runbook
