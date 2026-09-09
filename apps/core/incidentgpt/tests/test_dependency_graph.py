from incidentgpt.detector import dependency_graph


def _attr(service_name):
    return {"attributes": [{"key": "service.name", "value": {"stringValue": service_name}}]}


def test_extract_edges_checkout_calls_payment_and_inventory():
    trace = {
        "batches": [
            {
                "resource": _attr("checkout"),
                "scopeSpans": [
                    {
                        "spans": [
                            {"spanId": "root", "parentSpanId": ""},
                            {"spanId": "client-call-payment", "parentSpanId": "root"},
                            {"spanId": "client-call-inventory", "parentSpanId": "root"},
                        ]
                    }
                ],
            },
            {
                "resource": _attr("payment"),
                "scopeSpans": [{"spans": [{"spanId": "payment-server", "parentSpanId": "client-call-payment"}]}],
            },
            {
                "resource": _attr("inventory"),
                "scopeSpans": [
                    {"spans": [{"spanId": "inventory-server", "parentSpanId": "client-call-inventory"}]}
                ],
            },
        ]
    }

    edges = dependency_graph.extract_edges_from_trace(trace)

    assert edges == {("checkout", "payment"), ("checkout", "inventory")}


def test_extract_edges_ignores_same_service_spans():
    trace = {
        "batches": [
            {
                "resource": _attr("checkout"),
                "scopeSpans": [
                    {
                        "spans": [
                            {"spanId": "root", "parentSpanId": ""},
                            {"spanId": "internal", "parentSpanId": "root"},
                        ]
                    }
                ],
            }
        ]
    }
    assert dependency_graph.extract_edges_from_trace(trace) == set()
