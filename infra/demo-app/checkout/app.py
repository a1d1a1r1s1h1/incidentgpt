import os

import httpx
from fastapi import FastAPI
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from prometheus_fastapi_instrumentator import Instrumentator
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor

from tracing import configure_tracing

configure_tracing("checkout")

PAYMENT_URL = os.environ.get("PAYMENT_URL", "http://payment:8000")
INVENTORY_URL = os.environ.get("INVENTORY_URL", "http://inventory:8000")

app = FastAPI()
FastAPIInstrumentor.instrument_app(app)
# Traces alone cannot raise an alert -- Prometheus is what the
# Alertmanager path needs, so latency and dependency faults have
# a detection route rather than only OOM kills having one.
Instrumentator().instrument(app).expose(app)
HTTPXClientInstrumentor().instrument()


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/checkout")
async def checkout():
    async with httpx.AsyncClient(timeout=10.0) as client:
        payment_resp = await client.post(f"{PAYMENT_URL}/charge")
        inventory_resp = await client.post(f"{INVENTORY_URL}/reserve")
    return {"payment": payment_resp.json(), "inventory": inventory_resp.json()}
