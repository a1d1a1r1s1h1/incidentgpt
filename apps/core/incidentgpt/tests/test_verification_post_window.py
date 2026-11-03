"""Verification measures recovery from the fix onward, never from before it.

`verify_remediation_route` rebuilt the "after the fix" evidence with `build_context(..., executed_at)`, whose
window starts a lookback (10 minutes) BEFORE the time it is given. Any OOM kill in the 10 minutes before the
fix therefore stayed inside the "after" window for good, because the window is anchored to the fix and not to
now, and a normal run (inject, wait for the AI, approve) always has the injection's own OOM kills that close.
Verification could not pass. The 29 Oct demonstration incident was refused a second time, 538 s after the
restart, for exactly this reason: OOM kills at 22:59 were counted for a fix made at 23:06.
"""
from __future__ import annotations

import datetime
import json
from typing import Any

import pytest
from incidentgpt.api import ui
from incidentgpt.context import builder
from incidentgpt.correlation.rules import feature_value
from incidentgpt.remediation import repository as remediation_repository
from incidentgpt.verification import engine as verification_engine
from incidentgpt.verification import window
from test_ui_ai_mode import _ai_incident, _patch_console

UTC = datetime.timezone.utc
EXECUTED = datetime.datetime(2026, 10, 29, 23, 6, 7, tzinfo=UTC)
NOW = EXECUTED + datetime.timedelta(minutes=5)
SCOPE = {"namespace": "demo", "pod": "payment-old", "deployment": "payment"}


class _Prometheus:
    def query_range(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return {"status": "success", "data": {"resultType": "matrix", "result": []}}


class _Loki:
    def query_range(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return {"status": "success", "data": {"result": []}}


class _Tempo:
    def search_trace_ids(self, *args: Any, **kwargs: Any) -> list[str]:
        return []

    def get_trace(self, trace_id: str) -> dict[str, Any]:
        return {}


CLIENTS = builder.ContextClients(prometheus=_Prometheus(), loki=_Loki(), tempo=_Tempo(), k8s_core=None)  # type: ignore[arg-type]


def _oom(conn, pod: str, at: datetime.datetime) -> None:
    conn.execute(
        """
        INSERT INTO k8s_resource_events
            ("timestamp", resource_kind, namespace, resource_name, resource_uid, event_type, reason, observed_state)
        VALUES (%s, 'Pod', 'demo', %s, %s, 'MODIFIED', 'OOMKilled', %s)
        """,
        (at, pod, f"uid-{pod}-{at.timestamp()}", json.dumps({})),
    )
    conn.commit()


def _post_summary(conn, **kwargs: Any) -> dict[str, Any]:
    _raw, summary, _pointers = builder.build_context(CLIENTS, conn, SCOPE, EXECUTED, now=NOW, **kwargs)
    return summary


@pytest.mark.db
def test_an_oom_kill_before_the_fix_is_not_counted_as_after_it(scratch_db):
    _oom(scratch_db, "payment-old", EXECUTED - datetime.timedelta(minutes=7))  # inside the old 10-minute lookback

    post = _post_summary(scratch_db, lookback=datetime.timedelta(0))

    assert feature_value(post, "oom_killed_count") == 0
    assert verification_engine.SYMPTOM_RECOVERY["memory_exhaustion"](post) is True


@pytest.mark.db
def test_an_oom_kill_after_the_fix_still_counts(scratch_db):
    _oom(scratch_db, "payment-old", EXECUTED + datetime.timedelta(minutes=2))

    post = _post_summary(scratch_db, lookback=datetime.timedelta(0))

    assert feature_value(post, "oom_killed_count") == 1
    assert verification_engine.SYMPTOM_RECOVERY["memory_exhaustion"](post) is False


@pytest.mark.db
def test_an_incident_window_still_looks_back_ten_minutes_by_default(scratch_db):
    """Detection windows are unchanged: they need the lead-up to an incident. Only verification drops it."""
    _oom(scratch_db, "payment-old", EXECUTED - datetime.timedelta(minutes=7))

    assert feature_value(_post_summary(scratch_db), "oom_killed_count") == 1


def _row(conn, pod: str, kind: str, at: datetime.datetime) -> None:
    conn.execute(
        """
        INSERT INTO k8s_resource_events
            ("timestamp", resource_kind, namespace, resource_name, resource_uid, event_type, reason, observed_state)
        VALUES (%s, 'Pod', 'demo', %s, %s, %s, 'OOMKilled', %s)
        """,
        (at, pod, f"uid-{pod}", kind, json.dumps({})),
    )
    conn.commit()


class _Service:
    spec = type("Spec", (), {"selector": {"app": "payment"}})()


class _Pods:
    def __init__(self, *names: str) -> None:
        self.items = [type("Pod", (), {"metadata": type("Meta", (), {"name": name})()})() for name in names]


class _Core:
    """The cluster after the fix: the Service now fronts only the new pod."""

    def read_namespaced_service(self, name: str, namespace: str) -> Any:
        return _Service()

    def list_namespaced_pod(self, namespace: str, label_selector: str = "") -> Any:
        return _Pods("payment-new")


@pytest.mark.db
def test_the_pod_the_fix_removed_does_not_count_against_it(scratch_db):
    """Restarting the OOMKilled pod makes the watcher record its dying updates (status still says OOMKilled).
    Those describe the old pod's death, not a new kill, and arrive after the fix."""
    for kind, seconds in (("MODIFIED", 1), ("MODIFIED", 5), ("DELETED", 5)):
        _row(scratch_db, "payment-old", kind, EXECUTED + datetime.timedelta(seconds=seconds))
    clients = builder.ContextClients(prometheus=_Prometheus(), loki=_Loki(), tempo=_Tempo(), k8s_core=_Core())
    scope = {**SCOPE, "services": ["payment"]}

    _r, post, _p = builder.build_context(
        clients, scratch_db, scope, EXECUTED, now=NOW, lookback=datetime.timedelta(0), exclude_pods={"payment-old"}
    )

    assert feature_value(post, "oom_killed_count") == 0
    assert verification_engine.SYMPTOM_RECOVERY["memory_exhaustion"](post) is True


@pytest.mark.db
def test_the_old_pods_dying_updates_are_counted_without_the_exclusion(scratch_db):
    """The defect, pinned: with no exclusion a restart of the scoped pod is read as 'still OOMKilled'."""
    _row(scratch_db, "payment-old", "DELETED", EXECUTED + datetime.timedelta(seconds=5))
    clients = builder.ContextClients(prometheus=_Prometheus(), loki=_Loki(), tempo=_Tempo(), k8s_core=_Core())

    _r, post, _p = builder.build_context(
        clients, scratch_db, {**SCOPE, "services": ["payment"]}, EXECUTED, now=NOW, lookback=datetime.timedelta(0)
    )

    assert feature_value(post, "oom_killed_count") == 1


@pytest.mark.db
def test_a_new_pod_that_is_oom_killed_after_the_fix_still_fails_verification(scratch_db):
    """Excluding the removed pod must not blind the check: the replacement being killed is a real failure."""
    _row(scratch_db, "payment-old", "DELETED", EXECUTED + datetime.timedelta(seconds=5))
    _row(scratch_db, "payment-new", "MODIFIED", EXECUTED + datetime.timedelta(minutes=2))
    clients = builder.ContextClients(prometheus=_Prometheus(), loki=_Loki(), tempo=_Tempo(), k8s_core=_Core())

    _r, post, _p = builder.build_context(
        clients,
        scratch_db,
        {**SCOPE, "services": ["payment"]},
        EXECUTED,
        now=NOW,
        lookback=datetime.timedelta(0),
        exclude_pods={"payment-old"},
    )

    assert feature_value(post, "oom_killed_count") == 1
    assert verification_engine.SYMPTOM_RECOVERY["memory_exhaustion"](post) is False


def _start_failure_row(conn, pod: str, at: datetime.datetime) -> None:
    state = {"container_statuses": [{"name": "payment", "ready": False, "waiting_reason": "ImagePullBackOff"}]}
    conn.execute(
        """
        INSERT INTO k8s_resource_events
            ("timestamp", resource_kind, namespace, resource_name, resource_uid, event_type, reason, observed_state)
        VALUES (%s, 'Pod', 'demo', %s, %s, 'MODIFIED', NULL, %s)
        """,
        (at, pod, f"uid-{pod}-{at.timestamp()}", json.dumps(state)),
    )
    conn.commit()


@pytest.mark.db
def test_a_removed_pods_dying_pull_failure_does_not_count_against_a_rollback(scratch_db):
    """A rollback removes the broken pod, whose last updates still say ImagePullBackOff."""
    _start_failure_row(scratch_db, "payment-old", EXECUTED + datetime.timedelta(seconds=3))
    scope = {**SCOPE, "services": ["payment"]}

    _r, post, _p = builder.build_context(
        CLIENTS, scratch_db, scope, EXECUTED, now=NOW, lookback=datetime.timedelta(0), exclude_pods={"payment-old"}
    )

    assert feature_value(post, "container_start_failures") == 0
    assert verification_engine.SYMPTOM_RECOVERY["failed_deployment"](post) is True


@pytest.mark.db
def test_a_pod_that_is_still_failing_to_start_after_a_rollback_still_fails_verification(scratch_db):
    """The exclusion is only for pods that are gone: a broken pod that is still there is real evidence."""
    _start_failure_row(scratch_db, "payment-old", EXECUTED + datetime.timedelta(minutes=2))

    _r, post, _p = builder.build_context(CLIENTS, scratch_db, SCOPE, EXECUTED, now=NOW, lookback=datetime.timedelta(0))

    assert feature_value(post, "container_start_failures") == 1
    assert verification_engine.SYMPTOM_RECOVERY["failed_deployment"](post) is False


class _ClusterPods:
    """The cluster at verification time: these pods exist."""

    def __init__(self, *names: str, fails: bool = False) -> None:
        self._names, self._fails = names, fails

    def list_namespaced_pod(self, namespace: str, **kwargs: Any) -> Any:
        if self._fails:
            raise RuntimeError("cluster unreachable")
        return _Pods(*self._names)


def _verify_and_see_exclusions(monkeypatch, detail: dict[str, Any], cluster: _ClusterPods) -> set[str]:
    monkeypatch.delenv(window.ENV_VAR, raising=False)
    seen: dict[str, Any] = {}

    def fake_build_context(
        clients, conn, scope, detected_at, now=None, lookback=builder.LOOKBACK, exclude_pods=(), end_of_window=False
    ):
        seen["exclude_pods"] = set(exclude_pods)
        return None, {}, None

    at = datetime.datetime.now(UTC) - datetime.timedelta(seconds=400)
    outcome = {
        "approval": {"decision": "approved", "actor_id": "ops"},
        "execution": {"applied": True, "executed_at": at.isoformat(), "detail": detail},
        "pre_alerts": [],
    }
    _patch_console(monkeypatch, _ai_incident(remediation_outcome=outcome))
    monkeypatch.setattr(verification_engine, "verify_remediation", lambda *a, **k: {"remediation_verified": True})
    monkeypatch.setattr(remediation_repository, "record_verification", lambda *a, **k: None)
    monkeypatch.setattr(ui.context_builder, "build_context", fake_build_context)
    monkeypatch.setattr(ui, "context_clients", lambda: None)
    monkeypatch.setattr(ui, "core_v1", lambda: cluster)
    monkeypatch.setattr(ui, "_prometheus_client", lambda: None)
    monkeypatch.setattr(ui.triage, "active_alerts", lambda *a, **k: [])
    ui.verify_remediation_route("abc-123")
    return seen["exclude_pods"]


def test_only_the_replaced_pods_that_are_gone_are_left_out_of_the_after_evidence(monkeypatch):
    detail = {"rolled_back_to_revision": "2", "replaced_pods": ["payment-bad-xyz", "payment-good-abc"]}

    excluded = _verify_and_see_exclusions(monkeypatch, detail, _ClusterPods("payment-good-abc"))

    assert excluded == {"payment-bad-xyz"}  # the broken pod is gone; the one still running is still watched


def test_a_replaced_pod_that_is_still_there_stays_in_the_evidence(monkeypatch):
    detail = {"replaced_pods": ["payment-bad-xyz"]}

    assert _verify_and_see_exclusions(monkeypatch, detail, _ClusterPods("payment-bad-xyz")) == set()


def test_when_the_cluster_cannot_be_listed_only_the_restarted_pod_is_left_out(monkeypatch):
    detail = {"pod": "payment-old", "replaced_pods": ["payment-bad-xyz"]}

    assert _verify_and_see_exclusions(monkeypatch, detail, _ClusterPods(fails=True)) == {"payment-old"}


def test_the_verify_route_asks_for_a_window_that_starts_at_the_fix(monkeypatch):
    monkeypatch.delenv(window.ENV_VAR, raising=False)
    seen: dict[str, Any] = {}

    def fake_build_context(
        clients, conn, scope, detected_at, now=None, lookback=builder.LOOKBACK, exclude_pods=(), end_of_window=False
    ):
        seen["detected_at"] = detected_at
        seen["lookback"] = lookback
        seen["exclude_pods"] = set(exclude_pods)
        seen["end_of_window"] = end_of_window
        return None, {}, None

    at = datetime.datetime.now(UTC) - datetime.timedelta(seconds=400)
    outcome = {
        "approval": {"decision": "approved", "actor_id": "ops"},
        "execution": {
            "applied": True,
            "executed_at": at.isoformat(),
            "action": "restart_pod",
            "target": "payment",
            "detail": {"pod": "payment-old"},
        },
        "pre_alerts": [],
    }
    _patch_console(monkeypatch, _ai_incident(remediation_outcome=outcome))
    monkeypatch.setattr(verification_engine, "verify_remediation", lambda *a, **k: {"remediation_verified": True})
    monkeypatch.setattr(remediation_repository, "record_verification", lambda *a, **k: None)
    monkeypatch.setattr(ui.context_builder, "build_context", fake_build_context)
    monkeypatch.setattr(ui, "context_clients", lambda: None)
    monkeypatch.setattr(ui, "core_v1", lambda: _ClusterPods("payment-new"))
    monkeypatch.setattr(ui, "_prometheus_client", lambda: None)
    monkeypatch.setattr(ui.triage, "active_alerts", lambda *a, **k: [])

    ui.verify_remediation_route("abc-123")

    assert seen["detected_at"] == at
    assert seen["lookback"] == datetime.timedelta(0)
    assert seen["exclude_pods"] == {"payment-old"}  # the pod the restart removed
    assert seen["end_of_window"] is True  # where each pod ended up, not a startup burst's peak
