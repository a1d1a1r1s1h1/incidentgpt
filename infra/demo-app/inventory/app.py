from fastapi import FastAPI
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from prometheus_fastapi_instrumentator import Instrumentator

from tracing import configure_tracing

configure_tracing("inventory")

app = FastAPI()
FastAPIInstrumentor.instrument_app(app)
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
