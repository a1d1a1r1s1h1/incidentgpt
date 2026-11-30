"""What the running system says about the values the campaign froze.

The ledger header is compared with this, so it must not guess: a value it cannot find is left out, and the comparison
then fails naming it. Core and the watcher are identified by the image ID of the pod that is actually running, not by
a tag, because a tag can be re-pushed and an ID cannot."""
from __future__ import annotations

import json

from evaluation.campaign import plan, running
from evaluation.campaign.preflight import ProbeError
from incidentgpt.correlation import engine
from incidentgpt.reasoning.engine import REASONING_PROMPT_VERSION

PODS = ["-n", "incidentgpt", "get", "pods", "-o", "json"]


class FakeProbe:
    def __init__(self, pods=None, error=None):
        self.pods = pods or []
        self.error = error

    def kubectl(self, args):
        assert list(args) == PODS
        if self.error:
            raise self.error
        return json.dumps({"items": self.pods})


def _pod(name, image_id, phase="Running", deleting=False):
    metadata = {"name": name}
    if deleting:
        metadata["deletionTimestamp"] = "2026-12-01T00:00:00Z"
    return {"metadata": metadata, "status": {"phase": phase, "containerStatuses": [{"imageID": image_id}]}}


CORE = _pod("incidentgpt-core-abc", "docker.io/library/core@sha256:1111")
WATCHER = _pod("watcher-xyz", "docker.io/library/watcher@sha256:2222")


def test_the_values_come_from_the_code_that_pins_them_and_from_the_running_pods():
    values = running.running_values(FakeProbe([CORE, WATCHER, _pod("postgres-1", "pg")]))

    assert values == {
        "abstain_threshold": engine.ABSTAIN_THRESHOLD,
        "correlation_version": engine.CORRELATION_VERSION,
        "prompt_version": REASONING_PROMPT_VERSION,
        "embedder": "hashing-v1",
        "core_image_id": "docker.io/library/core@sha256:1111",
        "watcher_image_id": "docker.io/library/watcher@sha256:2222",
    }


def test_the_values_reported_are_exactly_the_ones_declared_live_verifiable():
    values = running.running_values(FakeProbe([CORE, WATCHER]))

    assert set(values) == set(running.LIVE_VERIFIED_KEYS)
    assert set(running.LIVE_VERIFIED_KEYS) <= set(plan.FROZEN_KEYS)


def test_a_pod_that_is_terminating_or_not_running_is_not_the_running_one():
    old = _pod("incidentgpt-core-old", "docker.io/library/core@sha256:OLD", deleting=True)
    pending = _pod("incidentgpt-core-pending", "docker.io/library/core@sha256:PENDING", phase="Pending")

    values = running.running_values(FakeProbe([old, pending, CORE, WATCHER]))

    assert values["core_image_id"] == "docker.io/library/core@sha256:1111"


def test_a_pod_that_is_missing_leaves_its_key_out_so_the_comparison_fails_by_name():
    values = running.running_values(FakeProbe([CORE]))

    assert "watcher_image_id" not in values
    assert plan.frozen_mismatches(
        {"watcher_image_id": "x"}, values, keys=("watcher_image_id",)
    )


def test_two_running_pods_with_different_images_are_not_guessed_between():
    other = _pod("incidentgpt-core-def", "docker.io/library/core@sha256:9999")

    values = running.running_values(FakeProbe([CORE, other, WATCHER]))

    assert "core_image_id" not in values


def test_two_running_pods_of_the_same_image_are_one_value():
    twin = _pod("incidentgpt-core-def", "docker.io/library/core@sha256:1111")

    assert running.running_values(FakeProbe([CORE, twin, WATCHER]))["core_image_id"] == "docker.io/library/core@sha256:1111"


def test_a_cluster_that_cannot_be_asked_is_an_error_not_a_silent_blank():
    try:
        running.running_values(FakeProbe(error=ProbeError("connection refused")))
    except ProbeError as error:
        assert "connection refused" in str(error)
    else:
        raise AssertionError("expected a ProbeError")
