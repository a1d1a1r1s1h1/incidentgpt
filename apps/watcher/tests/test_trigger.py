from watcher import trigger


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
