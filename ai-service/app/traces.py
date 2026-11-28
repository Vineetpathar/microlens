"""Collect step: normalise whatever trace evidence the caller supplies.

The caller passes the evidence it already has -- the gateway's 502
response (failingService + traceId) and, when available, the span
records. This module only normalises that evidence; it never invents
span IDs. When no spans are supplied, evidence_span_ids is empty and
the diagnosis says so, instead of citing spans that were never
observed. If the caller passed only a trace_id, the graph's collect
node looks the trace up in the trace store (see app/store.py).
"""

from __future__ import annotations


def normalise_span(raw: dict) -> dict:
    return {
        "span_id": str(raw.get("span_id") or raw.get("spanId") or ""),
        "service": str(raw.get("service") or ""),
        "name": str(raw.get("name") or ""),
        "status": str(raw.get("status") or "ok").lower(),
        "duration_ms": raw.get("duration_ms"),
        "error": raw.get("error"),
    }


def collect_trace(trace_id: str, failing_service: str | None,
                  error: str | None, spans: list[dict] | None) -> dict:
    """Build the trace record the correlate node works from."""
    normalised = [normalise_span(s) for s in (spans or [])]
    normalised = [s for s in normalised if s["service"]]
    # Where the evidence came from. "gateway-report" only when the
    # caller actually reported a failing service; a bare trace_id
    # with nothing else is "none", not a gateway report (that label
    # used to be applied whenever there were no spans, which lied
    # about evidence that never existed).
    if normalised:
        evidence_source = "spans"
    elif failing_service:
        evidence_source = "gateway-report"
    else:
        evidence_source = "none"
    return {
        "trace_id": trace_id,
        "failing_service_reported": failing_service,
        "error": error,
        "spans": normalised,
        "evidence_source": evidence_source,
    }
