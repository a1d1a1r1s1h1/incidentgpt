"""The minimum verification window: Verify cannot be used before it can measure recovery.

Three live incidents were verified within a minute of their fix and recorded `verification_failed`, an immutable
verdict that cannot be redone. The check compares the evidence window since execution, so a check made seconds
after a restart cannot show recovery. These tests pin the rule: before `executed_at + window`, the console
shows a wait instead of a live button, the route refuses without recording anything, and the read-only API says
when verification opens.
"""
from __future__ import annotations

import datetime

import pytest
from fastapi import HTTPException
from incidentgpt import pipeline
from incidentgpt.api import ui
from incidentgpt.remediation import repository as remediation_repository
from incidentgpt.verification import engine as verification_engine
from incidentgpt.verification import window
from test_ui_ai_mode import _ai_incident, _patch_console

UTC = datetime.timezone.utc
EXECUTED = datetime.datetime(2026, 10, 29, 23, 6, 7, tzinfo=UTC)


# --- the rule ---------------------------------------------------------------------------------------


def test_default_window_is_three_minutes():
    assert window.min_window_seconds({}) == 180


@pytest.mark.parametrize("raw,expected", [("0", 0), ("60", 60), ("  240 ", 240)])
def test_window_can_be_set_from_the_environment(raw, expected):
    assert window.min_window_seconds({window.ENV_VAR: raw}) == expected


@pytest.mark.parametrize("raw", ["", "soon", "-5", "1.5"])
def test_a_bad_setting_falls_back_to_the_default_rather_than_switching_the_guard_off(raw):
    assert window.min_window_seconds({window.ENV_VAR: raw}) == 180


def test_verification_opens_at_execution_plus_the_window():
    assert window.opens_at(EXECUTED, 180) == EXECUTED + datetime.timedelta(seconds=180)


@pytest.mark.parametrize(
    "elapsed,expected",
    [(0, 180), (12, 168), (179, 1), (179.2, 1), (180, 0), (500, 0)],
)
def test_seconds_remaining_rounds_up_and_never_goes_negative(elapsed, expected):
    now = EXECUTED + datetime.timedelta(seconds=elapsed)
    assert window.seconds_remaining(EXECUTED, now, 180) == expected


def test_a_zero_window_is_always_open():
    assert window.seconds_remaining(EXECUTED, EXECUTED, 0) == 0


@pytest.mark.parametrize("raw", [None, "", "not a time", 12])
def test_an_unusable_executed_at_means_there_is_no_wait_to_show(raw):
    assert window.executed_at_of({"executed_at": raw}) is None


def test_a_naive_executed_at_is_read_as_utc():
    assert window.executed_at_of({"executed_at": "2026-10-29T23:06:07"}) == EXECUTED


# --- the route --------------------------------------------------------------------------------------


def _executed(seconds_ago: float) -> dict:
    at = datetime.datetime.now(UTC) - datetime.timedelta(seconds=seconds_ago)
    return {
        "approval": {"decision": "approved", "actor_id": "ops"},
        "execution": {"applied": True, "executed_at": at.isoformat(), "action": "restart_pod", "target": "payment"},
        "pre_alerts": [],
    }


def _patch_verify(monkeypatch, calls):
    monkeypatch.setattr(verification_engine, "verify_remediation", lambda *a, **k: calls.append("verified") or {"remediation_verified": True})
    monkeypatch.setattr(remediation_repository, "record_verification", lambda *a, **k: calls.append("recorded"))
    monkeypatch.setattr(ui.context_builder, "build_context", lambda *a, **k: (None, {}, None))
    monkeypatch.setattr(ui, "context_clients", lambda: None)
    monkeypatch.setattr(ui, "_prometheus_client", lambda: None)
    monkeypatch.setattr(ui.triage, "active_alerts", lambda *a, **k: [])


def test_verify_before_the_window_is_refused_and_records_nothing(monkeypatch):
    monkeypatch.delenv(window.ENV_VAR, raising=False)
    _patch_console(monkeypatch, _ai_incident(remediation_outcome=_executed(seconds_ago=12)))
    calls: list[str] = []
    _patch_verify(monkeypatch, calls)

    with pytest.raises(HTTPException) as refused:
        ui.verify_remediation_route("abc-123")

    assert refused.value.status_code == 409
    assert "too early" in refused.value.detail
    assert calls == []  # no check was made, and no immutable verdict was written


def test_verify_after_the_window_goes_through(monkeypatch):
    monkeypatch.delenv(window.ENV_VAR, raising=False)
    _patch_console(monkeypatch, _ai_incident(remediation_outcome=_executed(seconds_ago=400)))
    calls: list[str] = []
    _patch_verify(monkeypatch, calls)

    ui.verify_remediation_route("abc-123")

    assert calls == ["verified", "recorded"]


def test_the_window_can_be_shortened_for_a_rehearsal(monkeypatch):
    monkeypatch.setenv(window.ENV_VAR, "5")
    _patch_console(monkeypatch, _ai_incident(remediation_outcome=_executed(seconds_ago=12)))
    calls: list[str] = []
    _patch_verify(monkeypatch, calls)

    ui.verify_remediation_route("abc-123")

    assert calls == ["verified", "recorded"]


# --- the console ------------------------------------------------------------------------------------

PLAN = {"action": "restart_pod", "target": "payment", "risk_level": "LOW", "rationale": "restart clears it"}
POLICY = {"allowed": True, "violations": []}


def _section(monkeypatch, seconds_ago: float) -> str:
    monkeypatch.delenv(window.ENV_VAR, raising=False)
    incident = _ai_incident(remediation_outcome=_executed(seconds_ago=seconds_ago))
    return ui._remediation_section(incident, PLAN, POLICY)


def test_the_console_shows_a_wait_instead_of_a_live_button_before_the_window(monkeypatch):
    html = _section(monkeypatch, seconds_ago=12)
    assert "Verify now" in html
    assert "disabled" in html
    assert "opens at" in html
    assert "cannot be redone" in html


def test_the_console_shows_the_live_button_once_the_window_has_passed(monkeypatch):
    html = _section(monkeypatch, seconds_ago=400)
    assert "Verify now" in html
    assert "disabled" not in html
    assert "opens at" not in html


# --- the read-only API ------------------------------------------------------------------------------


def _outcome(executed_at: datetime.datetime, verification=None) -> dict:
    outcome = {
        "approval": {"decision": "approved", "actor_id": "ops"},
        "execution": {"applied": True, "executed_at": executed_at.isoformat(), "action": "restart_pod", "target": "payment"},
    }
    if verification is not None:
        outcome["verification"] = verification
    return outcome


def test_the_verify_stage_says_when_verification_opens(monkeypatch):
    monkeypatch.delenv(window.ENV_VAR, raising=False)
    stages = pipeline.remediation_stages(_ai_incident(remediation_outcome=_outcome(EXECUTED)))
    assert stages["verify"] == {
        "status": "pending",
        "lines": ["executed 23:06:07Z", "verification opens 23:09:07Z"],
    }


def test_the_console_does_not_block_on_an_unusable_executed_at(monkeypatch):
    outcome = _executed(seconds_ago=1)
    outcome["execution"]["executed_at"] = "garbage"
    html = ui._remediation_section(_ai_incident(remediation_outcome=outcome), PLAN, POLICY)
    assert "Verify now" in html
    assert "disabled" not in html


def test_the_verify_stage_with_an_unusable_executed_at_still_says_it_ran(monkeypatch):
    outcome = _outcome(EXECUTED)
    outcome["execution"]["executed_at"] = "garbage"
    stages = pipeline.remediation_stages(_ai_incident(remediation_outcome=outcome))
    assert stages["verify"] == {"status": "pending", "lines": ["executed; not yet verified"]}


def test_the_verify_stage_still_says_nothing_executed_when_nothing_was(monkeypatch):
    stages = pipeline.remediation_stages(_ai_incident(remediation_outcome=None))
    assert stages["verify"] == {"status": "pending", "lines": ["nothing executed yet"]}


def test_a_recorded_verification_keeps_its_own_lines(monkeypatch):
    stages = pipeline.remediation_stages(
        _ai_incident(remediation_outcome=_outcome(EXECUTED, {"remediation_verified": True}))
    )
    assert stages["verify"]["status"] == "complete"
