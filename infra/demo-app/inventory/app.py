from fastapi import FastAPI
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from prometheus_fastapi_instrumentator import Instrumentator

from tracing import configure_tracing

configure_tracing("inventory")

app = FastAPI()
# Scrapes and probes are apparatus, not application traffic, and
# tracing them corrupts the measurements taken from traces. A
# /metrics scrape is a root span with no downstream call, so it
# scores a downstream-latency share of zero; with Prometheus
# scraping every 10s those spans were ~30% of the sample and
# pulled the mean from ~0.85 down to 0.60 during an injected
# delay -- far enough to cost the correct diagnosis. The alert
# rules already exclude these handlers for the same reason.
FastAPIInstrumentor.instrument_app(app, excluded_urls="/metrics,/health")
# Traces alone cannot raise an alert -- Prometheus is what the
# Alertmanager path needs, so latency and dependency faults have
# a detection route rather than only OOM kills having one.
Instrumentator().instrument(app).expose(app)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/reserve")
def reserve():
    return {"reserved": True}
