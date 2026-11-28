"""MicroLens MCP server (stdio transport).

Exposes the existing diagnosis graph as MCP tools so an MCP client
(Claude Desktop, an agent, or any MCP host) can ask MicroLens to
diagnose a failed trace, look a trace up in the store, or list the
seeded past incidents — without reimplementing any diagnosis logic.
Every tool here is a thin wrapper over code the FastAPI service
already uses: ``app.graph.diagnose_trace``, ``app.store.lookup_trace``
and ``app.retrieval.load_incidents``.

Run it from ``ai-service/`` (stdio transport — the client spawns it):

    python -m app.mcp_server

No API key is needed and no network call is made unless the diagnose
node has a free LLM key set in the environment (see ``app/llm.py``);
with no key the diagnosis comes from the retrieved runbook and
``llm_used`` is false, exactly as in the HTTP service.
"""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer

from . import retrieval, store
from .graph import diagnose_trace as _diagnose_trace

mcp = MCPServer(name="microlens")


@mcp.tool()
def diagnose_trace(
    trace_id: str,
    failing_service: str | None = None,
    error: str | None = None,
    spans: list[dict] | None = None,
) -> dict:
    """Diagnose a failed trace: name the failing service, cite the evidence span IDs, and suggest a fix from the most similar past incident.

    Give the trace_id and, when you have them, the failing service, the
    error text, and the trace spans (span_id, service, name, status,
    error). With only a trace_id, the trace store is consulted first.
    Returns the diagnosis JSON: failing_service, evidence_span_ids,
    likely_cause, suggested_fix, confidence, retrieved_incident_ids,
    llm_used, llm_provider.
    """
    return _diagnose_trace(
        trace_id=trace_id,
        failing_service=failing_service,
        error=error,
        spans=spans or [],
    )


@mcp.tool()
def get_trace(trace_id: str) -> dict:
    """Look up what the trace store knows about a trace_id (the gateway's failure report plus the spans recorded in the span log).

    Returns the stored report and spans, or {"error": "no trace stored"}
    when the store knows nothing about this trace_id.
    """
    found = store.lookup_trace(trace_id)
    if found is None:
        return {"error": "no trace stored", "trace_id": trace_id}
    return {"trace_id": trace_id, **found}


@mcp.tool()
def list_incidents() -> list[dict]:
    """List the 10 seeded past incidents (id, failing_service, likely_cause, suggested_fix) that diagnosis retrieves against."""
    return [
        {
            "id": incident.get("id"),
            "failing_service": incident.get("failing_service"),
            "likely_cause": incident.get("likely_cause"),
            "suggested_fix": incident.get("suggested_fix"),
        }
        for incident in retrieval.load_incidents()
    ]


if __name__ == "__main__":
    mcp.run()  # stdio transport by default
