from watcher import mapping


def _pod(container_statuses):
    return {
        "metadata": {
            "namespace": "demo",
            "name": "payment-abc",
            "uid": "uid-1",
            "resource_version": "100",
        },
        "status": {"container_statuses": container_statuses},
    }


def test_pod_to_row_oom_killed():
    pod = _pod(
        [
            {
                "name": "payment",
                "ready": False,
                "restart_count": 3,
                "state": {"waiting": None},
                "last_state": {"terminated": {"reason": "OOMKilled", "exit_code": 137}},
            }
        ]
    )
    row = mapping.pod_to_row("MODIFIED", pod)
    assert row["resource_kind"] == "Pod"
    assert row["reason"] == "OOMKilled"
    assert row["resource_uid"] == "uid-1"
    assert row["event_type"] == "MODIFIED"
    assert row["observed_state"]["container_statuses"][0]["restart_count"] == 3
    assert row["observed_state"]["container_statuses"][0]["last_terminated_exit_code"] == 137


def test_pod_to_row_crash_loop_backoff():
    pod = _pod(
        [
            {
                "name": "payment",
                "ready": False,
                "restart_count": 5,
                "state": {
                    "waiting": {
                        "reason": "CrashLoopBackOff",
                        "message": "back-off restarting failed container",
                    }
                },
                "last_state": {"terminated": None},
            }
        ]
    )
    row = mapping.pod_to_row("MODIFIED", pod)
    assert row["reason"] == "CrashLoopBackOff"


def test_pod_to_row_prefers_terminated_reason_over_waiting():
    pod = _pod(
        [
            {
                "name": "payment",
                "ready": False,
                "restart_count": 1,
                "state": {"waiting": {"reason": "CrashLoopBackOff"}},
                "last_state": {"terminated": {"reason": "OOMKilled", "exit_code": 137}},
            }
        ]
    )
    row = mapping.pod_to_row("MODIFIED", pod)
    assert row["reason"] == "OOMKilled"


def test_pod_to_row_healthy_has_no_reason():
    pod = _pod(
        [
            {
                "name": "payment",
                "ready": True,
                "restart_count": 0,
                "state": {"waiting": None},
                "last_state": {"terminated": None},
            }
        ]
    )
    row = mapping.pod_to_row("ADDED", pod)
    assert row["reason"] is None


def _event(event_type, reason):
    return {
        "metadata": {
            "namespace": "demo",
            "name": "payment.17f3a9c8",
            "uid": "evt-uid-1",
            "resource_version": "200",
        },
        "type": event_type,
        "reason": reason,
        "message": "0/3 nodes are available: insufficient memory",
        "count": 1,
        "involved_object": {"kind": "Pod", "name": "payment-abc", "uid": "uid-1"},
    }


def test_event_to_row_failed_scheduling_is_kept():
    row = mapping.event_to_row("ADDED", _event("Warning", "FailedScheduling"))
    assert row is not None
    assert row["resource_kind"] == "Event"
    assert row["reason"] == "FailedScheduling"
    assert row["observed_state"]["involved_object"]["name"] == "payment-abc"


def test_event_to_row_normal_type_is_dropped():
    row = mapping.event_to_row("ADDED", _event("Normal", "Scheduled"))
    assert row is None


def test_deployment_to_row():
    deployment = {
        "metadata": {
            "namespace": "demo",
            "name": "payment",
            "uid": "dep-uid-1",
            "resource_version": "300",
            "generation": 4,
        },
        "spec": {
            "replicas": 2,
            "template": {"spec": {"containers": [{"image": "incidentgpt-demo/payment:v2"}]}},
        },
        "status": {"ready_replicas": 1},
    }
    row = mapping.deployment_to_row("MODIFIED", deployment)
    assert row["resource_kind"] == "Deployment"
    assert row["observed_state"]["replicas_spec"] == 2
    assert row["observed_state"]["replicas_ready"] == 1
    assert row["observed_state"]["images"] == ["incidentgpt-demo/payment:v2"]


def test_replicaset_to_row_captures_owner_deployment():
    replicaset = {
        "metadata": {
            "namespace": "demo",
            "name": "payment-865f4b4b45",
            "uid": "rs-uid-1",
            "resource_version": "400",
            "owner_references": [{"kind": "Deployment", "name": "payment"}],
        },
        "spec": {
            "replicas": 1,
            "template": {"spec": {"containers": [{"image": "incidentgpt-demo/payment:local"}]}},
        },
        "status": {"ready_replicas": 1},
    }
    row = mapping.replicaset_to_row("ADDED", replicaset)
    assert row["resource_kind"] == "ReplicaSet"
    assert row["observed_state"]["owner_deployment"] == "payment"
