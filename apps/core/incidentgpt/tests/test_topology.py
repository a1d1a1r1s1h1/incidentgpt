from incidentgpt.detector import topology


def test_build_topology_full_chain():
    pod = {
        "metadata": {
            "name": "payment-865f4b4b45-2xlmw",
            "owner_references": [{"kind": "ReplicaSet", "name": "payment-865f4b4b45"}],
        },
        "spec": {"node_name": "incidentgpt-worker"},
    }
    replicaset = {
        "metadata": {
            "name": "payment-865f4b4b45",
            "owner_references": [{"kind": "Deployment", "name": "payment"}],
        }
    }
    endpointslices = [
        {
            "metadata": {"labels": {"kubernetes.io/service-name": "payment"}},
            "endpoints": [{"target_ref": {"kind": "Pod", "name": "payment-865f4b4b45-2xlmw"}}],
        },
        {
            "metadata": {"labels": {"kubernetes.io/service-name": "checkout"}},
            "endpoints": [{"target_ref": {"kind": "Pod", "name": "checkout-abc-123"}}],
        },
    ]

    result = topology.build_topology(pod, replicaset, endpointslices)

    assert result == {
        "pod": "payment-865f4b4b45-2xlmw",
        "node": "incidentgpt-worker",
        "replicaset": "payment-865f4b4b45",
        "deployment": "payment",
        "services": ["payment"],
    }


def test_build_topology_no_replicaset_owner():
    pod = {"metadata": {"name": "standalone-pod", "owner_references": []}, "spec": {"node_name": "node-1"}}
    result = topology.build_topology(pod, None, [])
    assert result["replicaset"] is None
    assert result["deployment"] is None
    assert result["services"] == []
