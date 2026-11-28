"""MicroLens AI service: POST /diagnose { trace_id }.

Run from ``microlens-starter/``:
    pip install -r ai-service/requirements.txt
    uvicorn app.main:app --app-dir ai-service --port 8000

A diagnosis needs evidence. The caller can supply it (failing_service,
error, spans) — or pass only ``trace_id`` and let the service look the
trace up in its store (see ``app/store.py``): the gateway POSTs a
failure report to ``/traces`` on every 502, and the services write
their spans to the shared span log.

Example -- payments timeout, using the gateway's 502 response as evidence:
    curl -X POST localhost:8000/diagnose -H 'Content-Type: application/json' -d '{
      "trace_id": "<traceId from the gateway 502>",
      "failing_service": "payments",
      "error": "payments failed",
      "spans": [{"span_id": "span-pay-1", "service": "payments",
                 "name": "payments.charge", "status": "error",
                 "duration_ms": 6000, "error": "gateway timeout"}]
    }'
"""

from __future__ import annotations

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from . import store
from .dotenv import load_dotenv, llm_keys_present
from .graph import diagnose_trace

# Load .env (project root, cwd, or ai-service/) into the environment
# before anything reads a key. Exported variables always win over
# .env, and a missing .env is a no-op. This runs at import so both
# uvicorn and the MCP server (which imports this module's graph)
# see the keys.
load_dotenv()

app = FastAPI(title="MicroLens AI service", version="0.4.0")


@app.on_event("startup")
def _log_llm_mode():
    keys = llm_keys_present()
    if keys:
        print(f"MicroLens AI service: LLM enabled via {', '.join(keys)}", flush=True)
    else:
        print(
            "MicroLens AI service: no LLM key found "
            "(GEMINI_API_KEY / NVIDIA_API_KEY / GROQ_API_KEY) — "
            "running in runbook mode (llm_used: false). "
            "Copy .env.example to .env and set a key, or export one, "
            "to enable live LLM diagnosis.",
            flush=True,
        )


class SpanIn(BaseModel):
    span_id: str = ""
    service: str
    name: str = ""
    status: str = "ok"
    duration_ms: float | None = None
    error: str | None = None


class DiagnoseRequest(BaseModel):
    trace_id: str
    failing_service: str | None = None
    error: str | None = None
    spans: list[SpanIn] = Field(default_factory=list)


class DiagnosisResponse(BaseModel):
    trace_id: str
    failing_service: str | None
    evidence_span_ids: list[str]
    likely_cause: str
    suggested_fix: str
    confidence: float
    retrieved_incident_ids: list[str]
    llm_used: bool
    llm_provider: str | None = None
    retrieval_source: str = "keyword"
    evidence_source: str


class TraceReportIn(BaseModel):
    trace_id: str
    failing_service: str | None = None
    error: str | None = None


@app.get("/health")
def health():
    return {"service": "ai-service", "status": "ok"}


@app.post("/traces")
def ingest_trace(report: TraceReportIn):
    """Store the gateway's failure report for a trace.

    Best-effort by design: the gateway calls this and ignores failures,
    so a down AI service never blocks the 502. The report lets a later
    ``POST /diagnose {"trace_id": ...}`` work without the caller
    re-supplying the evidence.
    """
    store.save_report(report.trace_id, report.failing_service, report.error)
    return {"stored": True, "trace_id": report.trace_id}


@app.get("/traces/{trace_id}")
def get_trace(trace_id: str):
    """What the store knows about a trace (report + recorded spans)."""
    found = store.lookup_trace(trace_id)
    if found is None:
        raise HTTPException(status_code=404, detail="no trace stored")
    return {"trace_id": trace_id, **found}


@app.post("/diagnose", response_model=DiagnosisResponse)
def diagnose(req: DiagnoseRequest):
    return diagnose_trace(
        trace_id=req.trace_id,
        failing_service=req.failing_service,
        error=req.error,
        spans=[s.model_dump() for s in req.spans],
    )
