import datetime
import json
import logging
import types

import pytest
from watcher import mapping, trigger

UTC = datetime.timezone.utc


def test_failure_family_for_known_reason():
    assert trigger.failure_family_for_reason("OOMKilled") == "memory_exhaustion"
    assert trigger.failure_family_for_reason("ImagePullBackOff") == "failed_deployment"


def test_failure_family_for_unknown_reason_is_none():
    assert trigger.failure_family_for_reason("SomeUnmappedReason") is None
    assert trigger.failure_family_for_reason(None) is None


def test_workload_for_pod_row_uses_resource_name():
    row = {"resource_kind": "Pod", "resource_name": "payment-865f4b4b45-2xlmw"}
    assert trigger._workload_for_row(row) == "payment-865f4b4b45-2xlmw"


def test_workload_for_event_row_uses_involved_object_name():
    row = {
        "resource_kind": "Event",
        "resource_name": "payment-865f4b4b45-2xlmw.18d37f6c30eaecd4",
        "observed_state": {"involved_object": {"kind": "Pod", "name": "payment-865f4b4b45-2xlmw"}},
    }
    assert trigger._workload_for_row(row) == "payment-865f4b4b45-2xlmw"


# --- an old termination is not a new failure ----------------------------------------------------------
#
# A pod keeps `lastState.terminated` (reason OOMKilled included) for as long as it lives, so every later update
# of that pod -- including the updates Kubernetes sends while a remediation deletes it -- still reads
# OOMKilled. On 12 Nov 2026 restart_pod deleted a pod that had been OOM-killed 27 minutes earlier, and the
# Watcher reported the old kill again: a second incident for a pod that was already being fixed.


def _pod(*, terminated=None, waiting=None):
    return {
        "metadata": {"namespace": "demo", "name": "payment-abc", "uid": "uid-1", "resource_version": "100"},
        "status": {
            "container_statuses": [
                {
                    "name": "payment",
                    "ready": False,
                    "restart_count": 1,
                    "state": {"waiting": waiting},
                    "last_state": {"terminated": terminated},
                }
            ]
        },
    }


def _oom(seconds_ago):
    """An OOM kill that finished `seconds_ago` seconds before now (None: the cluster gave no finish time)."""
    terminated = {"reason": "OOMKilled", "exit_code": 137}
    if seconds_ago is not None:
        terminated["finished_at"] = datetime.datetime.now(UTC) - datetime.timedelta(seconds=seconds_ago)
    return terminated


class _Posts:
    """What would have been sent to Core, and what Core answers (`status`: None = the test does not care)."""

    def __init__(self, monkeypatch, status=None):
        self.sent: list[dict] = []
        self.headers: list[dict] = []
        self.status = status

        def post(url, json=None, headers=None, timeout=None):
            self.sent.append(json)
            self.headers.append(headers or {})
            return types.SimpleNamespace(status_code=self.status) if self.status is not None else None

        monkeypatch.setattr(trigger.httpx, "post", post)


def test_a_termination_from_long_ago_does_not_open_an_incident(monkeypatch):
    posts = _Posts(monkeypatch)
    row = mapping.pod_to_row("MODIFIED", _pod(terminated=_oom(seconds_ago=27 * 60)))

    trigger.maybe_send_trigger(row)

    assert posts.sent == []


def test_an_oom_kill_that_just_happened_opens_an_incident(monkeypatch):
    posts = _Posts(monkeypatch)
    row = mapping.pod_to_row("MODIFIED", _pod(terminated=_oom(seconds_ago=3)))

    trigger.maybe_send_trigger(row)

    assert [p["failure_family"] for p in posts.sent] == ["memory_exhaustion"]
    assert posts.sent[0]["workload"] == "payment-abc"


def test_an_oom_kill_with_no_finish_time_still_opens_an_incident(monkeypatch):
    # Not being able to tell how old it is must not hide a real failure: keep reporting, as before.
    posts = _Posts(monkeypatch)
    row = mapping.pod_to_row("MODIFIED", _pod(terminated=_oom(seconds_ago=None)))

    trigger.maybe_send_trigger(row)

    assert len(posts.sent) == 1


@pytest.mark.parametrize("seconds_ago, reported", [(100, True), (119, True), (121, False), (600, False)])
def test_a_termination_counts_as_new_for_two_minutes(monkeypatch, seconds_ago, reported):
    posts = _Posts(monkeypatch)
    row = mapping.pod_to_row("MODIFIED", _pod(terminated=_oom(seconds_ago=seconds_ago)))

    trigger.maybe_send_trigger(row)

    assert (len(posts.sent) == 1) is reported


def test_a_waiting_reason_is_not_judged_by_an_old_termination(monkeypatch):
    # ImagePullBackOff is a state the pod is in right now, not an event in the past: always reported.
    posts = _Posts(monkeypatch)
    row = mapping.pod_to_row("MODIFIED", _pod(waiting={"reason": "ImagePullBackOff", "message": "x"}))

    trigger.maybe_send_trigger(row)

    assert [p["failure_family"] for p in posts.sent] == ["failed_deployment"]


def test_the_row_records_when_the_termination_finished_in_a_form_the_database_accepts():
    finished = datetime.datetime(2026, 11, 12, 22, 1, 39, tzinfo=UTC)
    terminated = {"reason": "OOMKilled", "exit_code": 137, "finished_at": finished}

    row = mapping.pod_to_row("MODIFIED", _pod(terminated=terminated))

    state = row["observed_state"]["container_statuses"][0]
    assert state["last_terminated_finished_at"] == "2026-11-12T22:01:39+00:00"
    json.dumps(row["observed_state"])  # the column is jsonb: a datetime object would not serialize


# --- the trigger is authenticated (Task 24) ------------------------------------------------------------------
#
# Core's /internal/incidents/trigger now requires the shared bearer token. A Watcher that sent no token would be
# refused for every trigger, which looks like "nothing is wrong" from the outside, so a refusal must be loud.

TOKEN = "internal-token-" + "x" * 30


def _fresh_oom_row():
    return mapping.pod_to_row("MODIFIED", _pod(terminated=_oom(seconds_ago=3)))


def test_the_trigger_carries_the_internal_token(monkeypatch):
    monkeypatch.setenv("INCIDENTGPT_INTERNAL_TOKEN", TOKEN)
    posts = _Posts(monkeypatch)

    trigger.maybe_send_trigger(_fresh_oom_row())

    assert posts.headers == [{"Authorization": f"Bearer {TOKEN}"}]


def test_without_a_token_the_trigger_says_so(monkeypatch, caplog):
    monkeypatch.delenv("INCIDENTGPT_INTERNAL_TOKEN", raising=False)
    posts = _Posts(monkeypatch)

    with caplog.at_level(logging.WARNING, logger=trigger.logger.name):
        trigger.maybe_send_trigger(_fresh_oom_row())

    assert posts.headers == [{}]  # nothing is invented; Core will refuse it
    assert "INCIDENTGPT_INTERNAL_TOKEN" in caplog.text


@pytest.mark.parametrize("status", [401, 503])
def test_a_trigger_that_core_refuses_is_logged_as_an_error(monkeypatch, caplog, status):
    monkeypatch.setenv("INCIDENTGPT_INTERNAL_TOKEN", TOKEN)
    _Posts(monkeypatch, status=status)

    with caplog.at_level(logging.ERROR, logger=trigger.logger.name):
        trigger.maybe_send_trigger(_fresh_oom_row())

    assert str(status) in caplog.text and "INCIDENTGPT_INTERNAL_TOKEN" in caplog.text


def test_an_accepted_trigger_is_not_logged_as_an_error(monkeypatch, caplog):
    monkeypatch.setenv("INCIDENTGPT_INTERNAL_TOKEN", TOKEN)
    _Posts(monkeypatch, status=200)

    with caplog.at_level(logging.ERROR, logger=trigger.logger.name):
        trigger.maybe_send_trigger(_fresh_oom_row())

    assert caplog.text == ""
